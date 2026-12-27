"""Command line: ``leanqa up`` for the panel, ``leanqa run`` for a one-off test, plus helpers."""

from __future__ import annotations

import asyncio
import json
import shutil
import socket
import sys
import threading
import webbrowser
from pathlib import Path
from typing import Any

import typer
from rich.console import Console
from rich.markup import escape
from rich.table import Table

from . import __version__
from .agents import CLI_AGENT_ID
from .config import get_settings

app = typer.Typer(add_completion=False, no_args_is_help=True,
                  help="LeanQA: real-browser web testing with the least possible AI spend.")
console = Console()
SEVERITY_STYLE = {"critical": "bold red", "high": "red", "medium": "yellow", "low": "blue", "info": "dim"}


@app.command()
def up(
    host: str | None = typer.Option(None, help="Address to listen on (default 127.0.0.1)."),
    port: int | None = typer.Option(None, help="Port of the panel (default 7878)."),
    no_open: bool = typer.Option(False, "--no-open", help="Do not open the panel in a browser."),
) -> None:
    """Start the web panel, the API and the MCP endpoint."""
    import uvicorn

    from .server.app import create_app
    from .serverlock import ServerLock, ServerRunning, port_free

    settings = get_settings()
    if host:
        settings.host = host
    if port:
        settings.port = port
    lock = ServerLock(settings.home)
    try:
        lock.acquire(port=settings.port, host=settings.host)
    except ServerRunning as exc:
        console.print(f"[red]{escape(str(exc))}[/]")
        raise typer.Exit(1) from None
    if not port_free(settings.host, settings.port):
        lock.release("not started: port in use")
        console.print(f"[red]Port {settings.port} is already in use by another program (perhaps a LeanQA with "
                      f"another data folder). Choose another with --port, or find it with "
                      f"`lsof -i :{settings.port}`.[/]")
        raise typer.Exit(1)
    shown_host = "localhost" if settings.host in ("0.0.0.0", "::") else settings.host
    url = f"http://{shown_host}:{settings.port}"
    console.print(f"[bold green]LeanQA {__version__}[/]  panel: [link={url}]{url}[/link]   MCP for agents: {url}/mcp")
    console.print(f"[dim]data: {settings.home}   stop with Ctrl+C[/]")
    if settings.open_browser and not no_open and not Path("/.dockerenv").exists():
        threading.Timer(1.2, lambda: webbrowser.open(url)).start()
    try:
        uvicorn.run(create_app(settings), host=settings.host, port=settings.port, log_level="warning",
                    timeout_graceful_shutdown=5)  # open streams (MCP, live view) do not hold the stop
    finally:
        lock.release()


@app.command()
def run(
    target: str = typer.Argument("", help="Project folder or the URL of a running app (or use --project)."),
    project_id: str | None = typer.Option(None, "--project", help="The id of a project LeanQA already knows "
                                          "(shown in the panel, or by list_projects over MCP)."),
    url: str | None = typer.Option(None, help="URL of the running app when TARGET is a folder."),
    goal: str = typer.Option("", help='What to test in plain words, e.g. "forms" or "accessibility on mobile".'),
    ai: str | None = typer.Option(None, help="AI mode for this run: off, minimal or full."),
    headed: bool = typer.Option(False, "--headed", help="Show the browser window."),
    yes: bool = typer.Option(False, "--yes", "-y", help="Approve starting the app and submitting test data."),
    as_json: bool = typer.Option(False, "--json", help="Print the result as JSON."),
    report: Path | None = typer.Option(None, help="Write a report: .html, .xml (JUnit) or .json."),
    fail_on: str | None = typer.Option(None, "--fail-on", help="Exit 1 only when there are NEW issues (not in the "
                                       "baseline) at this severity or worse: critical, high, medium, low, info."),
    changed: list[str] | None = typer.Option(None, "--changed", help="A changed file; its pages are tested first. "
                                             "Repeat for several."),
    since: str | None = typer.Option(None, "--since", help="Use the files changed since this git ref "
                                     "(e.g. origin/main) as --changed."),
    only_changed: bool = typer.Option(False, "--only-changed", help="Test only the pages the changes lead to."),
    unattended: bool = typer.Option(False, "--unattended", help="Never wait for an answer (as in leanqa.yml)."),
    settings_json: str | None = typer.Option(None, "--settings", help="Project-file keys as JSON; they win over "
                                             "leanqa.yml."),
    secret: list[str] | None = typer.Option(None, "--secret", help="NAME=value for this run only (a password the "
                                            "project file's *_env keys or ${NAME} in scenarios name); never stored. "
                                            "Repeat for several."),
    env_file: Path | None = typer.Option(None, "--env-file", help="A file of NAME=value lines, used like --secret."),
    path: list[str] | None = typer.Option(None, "--path", help="Test only this path (e.g. /checkout or /admin/*). "
                                          "Repeat for several."),
    check: list[str] | None = typer.Option(None, "--check", help="Run only this check (a11y, seo, forms, ...; "
                                           "\"scenarios\" for the scenarios alone). Repeat for several."),
    selector: str = typer.Option("", "--selector", help="Test only this part of each page (a CSS selector)."),
    follow_links: bool = typer.Option(False, "--follow-links", help="With --path: also open the pages they link to."),
    signin: str = typer.Option("", "--signin", help="skip: never sign in and never ask for an account; ask: ask "
                               "when a page needs one, whatever the goal says. Default: as the goal says."),
    skip_check: list[str] | None = typer.Option(None, "--skip-check", help="Leave this check out (same names as "
                                                "--check, e.g. forms or clicks). Repeat for several."),
) -> None:
    """Test a project or URL once, in the terminal. Exit code 1 when problems are found (with --fail-on: only new
    issues at that severity or worse), 2 when the run could not start or every failure was the harness's (the
    scenario as written, LeanQA, the environment), not the app's."""
    if not target and not project_id:
        console.print("[red]Give a project folder, a URL, or --project <id>.[/]")
        raise typer.Exit(2)
    exit_code = asyncio.run(_run(target, url, goal, ai, headed, yes, as_json, report, fail_on=fail_on,
                                 changed=list(changed or []), since=since, only_changed=only_changed,
                                 unattended=unattended, settings_json=settings_json, project_id=project_id,
                                 secrets=_cli_secrets(secret, env_file),
                                 scope=_cli_scope(path, check, selector, follow_links),
                                 signin=signin, skip_checks=list(skip_check or [])))
    raise typer.Exit(exit_code)


def _project_at(core: Any, target: str) -> dict[str, Any] | None:
    """The project last tested at this address: first at the exact URL (as an earlier `leanqa run <url>` stored
    it), then at its origin (as test_website and connect store it), so a URL with a path finds the project too."""
    from urllib.parse import urlsplit

    from . import serverlock

    known = core.find_project_by_url(target)
    if known is None:
        parts = urlsplit(target)
        origin = f"{parts.scheme}://{parts.netloc}"
        if origin != target.rstrip("/"):
            known = core.find_project_by_url(origin)
            if known is not None:
                serverlock.log(core.settings.home, f"cli: {target} bound to project {known['id']} by its origin")
    return known


def _cli_scope(paths: list[str] | None, checks: list[str] | None, selector: str,
               follow_links: bool) -> dict[str, Any] | None:
    """The part of the project to test, as test_website takes it; None for the whole project."""
    if not paths and not checks and not selector:
        if follow_links:
            console.print("[red]--follow-links needs --path[/]")
            raise typer.Exit(2)
        return None
    return {"paths": list(paths or []), "checks": list(checks or []), "selector": selector,
            "follow_links": follow_links}


def _cli_secrets(pairs: list[str] | None, env_file: Path | None) -> dict[str, str]:
    from .secrets import read_env_file

    values = read_env_file(env_file) if env_file else {}
    if env_file and not env_file.is_file():
        console.print(f"[red]--env-file {env_file} does not exist[/]")
        raise typer.Exit(2)
    for pair in pairs or []:
        name, sep, value = pair.partition("=")
        if not sep or not name.strip():
            console.print("[red]--secret needs NAME=value[/]")
            raise typer.Exit(2)
        values[name.strip()] = value
    return values


def fail_exit(status: str, new_issues: list[dict[str, Any]], fail_on: str) -> int:
    """The exit code for scripts: 2 the run did not finish, 1 a new issue at ``fail_on`` or worse, else 0."""
    from .engine.context import SEVERITIES

    if status in ("interrupted", "cancelled"):
        return 2
    worst = SEVERITIES.index(fail_on)
    return 1 if any(SEVERITIES.index(i["severity"]) <= worst for i in new_issues if i["severity"] in SEVERITIES) else 0


def _git_changed(folder: str, ref: str) -> list[str]:
    import subprocess

    done = subprocess.run(["git", "diff", "--name-only", ref], cwd=folder, capture_output=True, text=True, check=False)
    if done.returncode != 0:
        raise ValueError(f"git diff --name-only {ref} failed: {(done.stderr or done.stdout).strip()[:300]}")
    return [line.strip() for line in done.stdout.splitlines() if line.strip()]


async def _run(target: str, url: str | None, goal: str, ai: str | None, headed: bool, yes: bool,
               as_json: bool, report: Path | None, *, fail_on: str | None = None, changed: list[str] | None = None,
               since: str | None = None, only_changed: bool = False, unattended: bool = False,
               settings_json: str | None = None, project_id: str | None = None,
               secrets: dict[str, str] | None = None, scope: dict[str, Any] | None = None, signin: str = "",
               skip_checks: list[str] | None = None) -> int:
    from .core import LeanQA, NotFound
    from .reports import render_report
    from .scenarios import generator
    from .scenarios import scope as scoping

    try:  # the same reading of both options as test_website's
        signin_mode = scoping.signin_choice(signin, goal)
        skipped, skip_unknown = scoping.split_skipped(skip_checks)
    except scoping.ScopeError as exc:
        console.print(f"[red]{escape(str(exc).split(' Known: ')[0])}[/]")
        return 2
    if skip_unknown:
        console.print(f"[yellow]unknown check name {escape(scoping.unknown_text(skip_unknown))} left out of "
                      "--skip-check; the others were skipped.[/]")

    settings = get_settings().model_copy(update={"headless": not headed, "extension": headed and get_settings().extension})
    core = LeanQA(settings)
    is_url = target.startswith(("http://", "https://"))
    if fail_on and fail_on not in SEVERITY_STYLE:
        console.print(f"[red]--fail-on must be one of {', '.join(SEVERITY_STYLE)}[/]")
        return 2
    try:
        # The same folder is the same project every time: its baseline and history carry over.
        if project_id:
            known = core.project(project_id)
        else:
            known = _project_at(core, target) if is_url else (
                core.find_project_by_path(target) if Path(target).is_dir() else None)
        project = known or await core.create_project(
            path="" if is_url else target, base_url=target if is_url else (url or ""), with_outline=False)
        if url and not is_url:
            project = core.update_project(project["id"], {"base_url": url})
        if since and project["path"]:
            changed = [*(changed or []), *_git_changed(project["path"], since)]
        settings_override: Any = json.loads(settings_json) if settings_json else None
        if unattended:
            settings_override = {**(settings_override or {}), "unattended": True}
    except (ValueError, FileNotFoundError, NotFound) as exc:
        console.print(f"[red]{exc}[/]")
        return 2

    scenarios = None
    scenario_ids: list[str] | None = None
    if goal:
        scenarios, needs_flow = generator.scenarios_for_goal(goal)
        if needs_flow and core.router().text_enabled:
            scenarios = await generator.plan_with_ai(core.router(), project, goal) + scenarios
    if skipped:
        if scope and not scoping.scenarios_only(scope["checks"]):
            kept = [c for c in (scope["checks"] or scoping.DEFAULT_CHECKS) if c not in skipped]
            scope = {**scope, "checks": kept}
            left = bool(kept)
        elif scenarios:
            scenarios = generator.drop_checks(scenarios, skipped)
            left = bool(scenarios)
        else:  # the project's saved scenarios: the smart packs of a skipped check are left out
            rows = [r for r in core.scenarios(project["id"]) if r["enabled"]]
            keep = [r["id"] for r in rows if not (r["source"] == "smart" and generator.pack_dropped(r["origin"], skipped))]
            scenario_ids = keep if len(keep) != len(rows) else None
            left = bool(keep)
        if not left:
            console.print("[red]--skip-check left out every check of this run, so nothing was started.[/]")
            return 2
    queue = core.hub.subscribe()

    async def printer() -> None:
        while True:
            event = await queue.get()
            kind = event["type"]
            if kind == "signin.request":
                request = event["request"]
                values = await asyncio.to_thread(_ask_signin, request) if sys.stdin.isatty() else None
                try:
                    core.answer_credentials(request["id"], values, remember=False)
                except Exception:
                    pass  # already answered elsewhere (e.g. in the panel)
                continue
            if as_json:
                continue
            if kind == "scenario.start":
                console.print(f"\n[bold]{escape(event['name'])}[/]")
            elif kind == "step" and event["status"] != "running":
                mark = {"passed": "[green]✓[/]", "healed": "[yellow]~[/]", "failed": "[red]✗[/]", "skipped": "[dim]–[/]"}[event["status"]]
                extra = f" [dim]{escape(event.get('note') or event.get('error', ''))}[/]" if event.get("note") or event.get("error") else ""
                console.print(f"  {mark} {escape(event['label'])}{extra}")
            elif kind == "issue":
                issue = event["issue"]
                console.print(f"    [{SEVERITY_STYLE[issue['severity']]}]{issue['severity']:8}[/] {escape(issue['title'])}")
            elif kind == "log" and event.get("level") in ("warning", "error"):
                console.print(f"  [dim]{escape(event['message'])}[/]")
            elif kind == "permission.request":
                detail = event["permission"]["detail"]
                allow = yes or (sys.stdin.isatty() and typer.confirm(f"Allow LeanQA to: {detail}?", default=True))
                core.answer_permission(event["permission"]["id"], allow, remember=False)

    printing = asyncio.create_task(printer())
    try:
        started = await core.start_run(project["id"], scenarios=scenarios, scenario_ids=scenario_ids, options={
            "ai_mode": ai, "auto_approve": yes, "settings": settings_override, "changed_files": changed or [],
            "bound_by": "address" if is_url else "folder", **({"signin": "skip"} if signin_mode == "skip" else {}),
            "only_changed": only_changed, **({"scope": scope} if scope else {})}, secrets=secrets or None)
        finished = await core.wait_run(started["id"])
        await asyncio.sleep(0.1)
    except ValueError as exc:
        console.print(f"[red]{exc}[/]")
        return 2
    finally:
        printing.cancel()

    if report:
        fmt = report.suffix.lstrip(".").lower() or "html"
        content, _ = render_report(core, finished["id"], fmt)
        report.write_bytes(content)
    detail = core.run_detail(finished["id"])
    compare = core.compare(finished["id"]) if detail.get("summary") else {"new": [], "shown": [], "baseline": 0,
                                                                         "groups": 0}
    spec_fail = (((detail.get("options") or {}).get("spec") or {}).get("report") or {}).get("fail_on") or ""
    await core.shutdown()

    if as_json:
        print(json.dumps({"status": detail["status"], "summary": detail["summary"], "error": detail["error"],
                          "issues": [{**{k: i[k] for k in ("id", "severity", "kind", "title", "url", "screenshot")},
                                      "origin": i["origin"], "third_party": i["third_party"]}
                                     for i in detail["issues"]]}, ensure_ascii=False, indent=2))
    else:
        _print_summary(detail, report)
        if detail.get("summary"):
            from .mcp.server import new_count_text

            console.print(f"New since the baseline: {new_count_text(compare)}"
                          + ("" if compare["baseline"] else " (no baseline yet: `leanqa baseline accept "
                             f"{escape(target)}` accepts these)"))
    threshold = fail_on or spec_fail
    if threshold:
        from .engine.context import issue_origin

        own = [i for i in compare["new"] if issue_origin(i) == "own"]
        return fail_exit(detail["status"], own, threshold)
    if detail["status"] == "incomplete" and (detail.get("summary") or {}).get("harness_only"):
        return 2  # every failure was the harness's (scenario, LeanQA, environment): not an app defect
    return 0 if detail["status"] in ("passed", "incomplete") else 1  # incomplete: said, not a failure


def _ask_signin(request: dict[str, Any]) -> dict[str, str] | None:
    """Ask in the terminal for the sign-in details a page wants. Leaving one empty continues without signing in."""
    console.print(f"\n[bold]{escape(request['url'])} asks to sign in.[/] "
                  "[dim]Leave a field empty to continue without signing in. "
                  "Set LEANQA_SIGNIN_USER / LEANQA_SIGNIN_PASSWORD to skip this question.[/]")
    values: dict[str, str] = {}
    for item in request["fields"]:
        value = typer.prompt(f"  {item['label']}", default="", show_default=False, hide_input=bool(item.get("secret")))
        if not value.strip():
            return None
        values[item["kind"]] = value.strip()
    return values


def _print_summary(detail: dict[str, Any], report: Path | None) -> None:
    summary = detail.get("summary") or {}
    if detail["status"] == "error":
        console.print(f"\n[red]Run stopped:[/] {detail['error']}")
        return
    table = Table(title="Issues", show_lines=False, expand=True)
    table.add_column("Severity", no_wrap=True)
    table.add_column("Kind", no_wrap=True)
    table.add_column("Problem")
    table.add_column("Where", overflow="fold")
    for issue in detail["issues"][:60]:
        from urllib.parse import urlsplit

        table.add_row(f"[{SEVERITY_STYLE[issue['severity']]}]{issue['severity']}[/]", issue["kind"], escape(issue["title"]),
                      urlsplit(issue["url"]).path or "/")
    console.print()
    if detail["issues"]:
        console.print(table)
    sc, ai = summary.get("scenarios", {}), summary.get("ai", {})
    style = {"passed": "green", "incomplete": "yellow"}.get(detail["status"], "red")
    if sc.get("incomplete"):
        console.print(f"[yellow]{sc['incomplete']} scenario(s) end on an action nothing checked:[/] "
                      + escape(", ".join(sc.get("incomplete_names") or [])))
    console.print(
        f"[bold {style}]{detail['status'].upper()}[/]  {sc.get('passed', 0)}/{sc.get('total', 0)} scenarios, "
        f"{summary.get('pages', 0)} pages, {len(detail['issues'])} issues, {summary.get('duration_ms', 0) / 1000:.0f}s. "
        f"AI: {ai.get('calls', 0)} calls, ${ai.get('cost_usd', 0):.4f}."
    )
    from .scenarios.scope import coverage_verdict, describe

    if summary.get("scope"):
        console.print(f"[dim]Scope: {escape(describe(summary['scope'], summary.get('visited'), summary.get('audits')))}[/]")
    verdict = coverage_verdict(summary)
    if verdict:
        style = "yellow" if verdict["state"] == "incomplete" else "dim"
        console.print(f"[{style}]{escape(verdict['text'])}[/]")
    notices = summary.get("notices") or []
    if notices:
        console.print("\n[bold yellow]Needs your attention[/] (LeanQA was not sure, so results may be incomplete):")
        for n in notices:
            console.print(f"  [yellow]•[/] {escape(n['title'])}" + (" [dim](×" + str(n["count"]) + ")[/]" if n.get("count", 1) > 1 else ""))
            console.print(f"    [dim]{escape(n['detail'])}[/]")
        if summary.get("needs_model"):
            console.print("  [cyan]For better accuracy add a cheap " + " and ".join(summary["needs_model"])
                          + " model: `leanqa up` → Settings → AI, or LEANQA_TEXT_MODEL in .env.[/]")
    console.print(f"[dim]screenshots: {get_settings().artifacts_dir / detail['id']}"
                  + (f"   report: {report}" if report else "") + "[/]")


@app.command()
def load(
    target: str = typer.Argument("", help="Project folder or the URL of a running app (or use --project)."),
    project_id: str | None = typer.Option(None, "--project", help="The id of a project LeanQA already knows."),
    kind: str = typer.Option("load", help="smoke, load, stress, spike, soak or burst."),
    users: int = typer.Option(0, help="Peak simultaneous visitors (0: the kind's default)."),
    duration: float = typer.Option(0, "--duration", help="Seconds in all (0: the kind's default)."),
    path: list[str] | None = typer.Option(None, "--path", help="A page to request; repeat for several."),
    profile: str = typer.Option("", help="A test named in leanqa.yml load.profiles."),
    p95: float | None = typer.Option(None, "--p95", help="Fail when the 95th percentile is slower (ms)."),
    errors: float | None = typer.Option(None, "--errors", help="Fail above this share of failed requests (0.01 = 1%)."),
    yes: bool = typer.Option(False, "--yes", "-y", help="The user agreed: a host outside this machine, or writes."),
    as_json: bool = typer.Option(False, "--json", help="Print the result as JSON."),
    secret: list[str] | None = typer.Option(None, "--secret", help="NAME=value for a role's sign-in."),
    env_file: Path | None = typer.Option(None, "--env-file", help="A file of NAME=value lines."),
) -> None:
    """Run a load or stress test and print what it found. Exit 1 when a threshold broke (stress: when the app broke
    below --users), 2 when it could not run."""
    if not target and not project_id:
        console.print("[red]Give a project folder, a URL, or --project <id>.[/]")
        raise typer.Exit(2)
    thresholds = {k: v for k, v in (("p95_ms", p95), ("error_rate", errors)) if v is not None}
    spec = {"kind": kind, "users": users, "duration_s": duration, "thresholds": thresholds or None,
            "targets": [{"path": p} for p in path or []]}
    raise typer.Exit(asyncio.run(_load(target, project_id, spec, profile, yes, as_json,
                                       _cli_secrets(secret, env_file))))


async def _load(target: str, project_id: str | None, spec: dict[str, Any], profile: str, yes: bool, as_json: bool,
                secrets: dict[str, str]) -> int:
    from .core import LeanQA, NotFound
    from .mcp.server import load_lines

    core = LeanQA(get_settings().model_copy(update={"headless": True, "extension": False}))
    try:
        is_url = target.startswith(("http://", "https://"))
        if project_id:
            project = core.project(project_id)
        else:
            known = _project_at(core, target) if is_url else core.find_project_by_path(target)
            project = known or await core.create_project(path="" if is_url else target,
                                                         base_url=target if is_url else "", with_outline=False)
        started = await core.start_load_test(project["id"], {k: v for k, v in spec.items() if v},
                                             profile=profile, user_confirmed=yes, secrets=secrets or None)
        console.print(f"[dim]load test {started['id']} started; Ctrl+C stops it[/]")
        finished = await core.wait_run(started["id"])
    except (ValueError, NotFound, FileNotFoundError) as exc:
        console.print(f"[red]{exc}[/]")
        await core.shutdown()
        return 2
    detail = core.run_detail(finished["id"])
    await core.shutdown()
    result = (detail.get("summary") or {}).get("load")
    if as_json:
        print(json.dumps({"status": detail["status"], "error": detail["error"], "load": result,
                          "issues": [{k: i[k] for k in ("severity", "title", "description")} for i in detail["issues"]]},
                         ensure_ascii=False, indent=2))
    else:
        for line in load_lines(result, finished["id"], full=True):
            console.print(escape(line))
        for issue in detail["issues"]:
            console.print(f"[{SEVERITY_STYLE[issue['severity']]}]{issue['severity']:8}[/] {escape(issue['title'])}")
        if detail.get("error"):
            console.print(f"[red]{escape(detail['error'])}[/]")
    if detail["status"] in ("interrupted", "cancelled"):
        return 2
    if detail["status"] == "incomplete" and (detail.get("summary") or {}).get("harness_only"):
        return 2  # every failure was the harness's (scenario, LeanQA, environment): not an app defect
    return 0 if detail["status"] in ("passed", "incomplete") else 1  # incomplete: said, not a failure


@app.command()
def init(
    path: Path = typer.Argument(Path("."), help="Project folder."),
    force: bool = typer.Option(False, "--force", help="Overwrite an existing leanqa.yml."),
) -> None:
    """Write a leanqa.yml suggested from the project's code, so runs need no answers from anyone."""
    from . import projectfile
    from .analyzer.recipes import suggest_file

    folder = path.expanduser().resolve()
    if not folder.is_dir():
        console.print(f"[red]not a folder: {folder}[/]")
        raise typer.Exit(2)
    existing = projectfile.find(folder)
    if existing and not force:
        console.print(f"{existing} already exists (use --force to replace it). Suggested content:\n")
        print(suggest_file(str(folder)))
        return
    target = folder / "leanqa.yml"
    target.write_text(suggest_file(str(folder)), encoding="utf-8")
    console.print(f"[green]wrote {target}[/]. Check it, set the environment variables it names, and commit it.")


baseline_app = typer.Typer(help="Issues accepted once are not reported as new again.")
app.add_typer(baseline_app, name="baseline")


projects_app = typer.Typer(help="The projects LeanQA knows: list them, delete one bound to a wrong address.")
app.add_typer(projects_app, name="projects")


@projects_app.command("list")
def projects_list() -> None:
    """Every project: id, name, address and folder."""
    from .core import LeanQA

    core = LeanQA(get_settings())
    for project in core.db.query("SELECT id, name, base_url, path FROM projects ORDER BY created_at"):
        console.print(f"{project['id']}  {escape(project['name'])}  {project['base_url'] or '-'}  "
                      f"{escape(project['path'] or '-')}")


@projects_app.command("rm")
def projects_rm(project_id: str = typer.Argument(..., help="The project's id (leanqa projects list).")) -> None:
    """Delete a project with its runs, issues and scenarios. Its folder is not touched."""
    from . import serverlock
    from .core import LeanQA, NotFound

    core = LeanQA(get_settings())
    try:
        project = core.project(project_id)
    except NotFound:
        console.print(f"[red]no project {project_id}[/]")
        raise typer.Exit(2) from None
    core.delete_project(project_id)
    serverlock.log(core.settings.home, f"cli projects rm: {project_id} ({project['base_url']})")
    console.print(f"deleted project {project_id} ({escape(project['name'])}, {project['base_url'] or 'no address'})")


@baseline_app.command("accept")
def baseline_accept(
    target: str = typer.Argument(..., help="Project folder or URL."),
    run_id: str | None = typer.Option(None, "--run", help="The run to accept (default: the latest finished one)."),
) -> None:
    """Accept the issues of a run: later runs report only what is new."""
    from .core import LeanQA

    core = LeanQA(get_settings())
    project = core.find_project_by_url(target) if target.startswith("http") else core.find_project_by_path(target)
    if project is None:
        console.print(f"[red]no project for {target}; run it once first[/]")
        raise typer.Exit(2)
    if run_id is None:
        row = core.db.one("SELECT id FROM runs WHERE project_id = ? AND status IN ('passed', 'failed') "
                          "ORDER BY created_at DESC LIMIT 1", [project["id"]])
        if row is None:
            console.print("[red]this project has no finished run yet[/]")
            raise typer.Exit(2)
        run_id = row["id"]
    console.print(f"accepted {core.accept_baseline(run_id)} issues from run {run_id}")


@baseline_app.command("clear")
def baseline_clear(target: str = typer.Argument(..., help="Project folder or URL.")) -> None:
    """Forget the baseline: every issue is new again."""
    from .core import LeanQA

    core = LeanQA(get_settings())
    project = core.find_project_by_url(target) if target.startswith("http") else core.find_project_by_path(target)
    if project is None:
        console.print(f"[red]no project for {target}[/]")
        raise typer.Exit(2)
    core.clear_baseline(project["id"])
    console.print("baseline cleared")


@app.command()
def analyze(
    path: Path = typer.Argument(..., help="Project folder."),
    as_json: bool = typer.Option(False, "--json", help="Print the full analysis as JSON."),
) -> None:
    """Describe a project without running it: stack, start command, routes and tests."""
    from .analyzer import analyze_project

    try:
        analysis = analyze_project(path)
    except FileNotFoundError as exc:
        console.print(f"[red]{exc}[/]")
        raise typer.Exit(2) from None
    if as_json:
        print(json.dumps(analysis, ensure_ascii=False, indent=2))
        return
    tests = analysis["tests"]
    console.print(f"[bold]{path.resolve().name}[/]  {analysis['files']} files")
    console.print("Languages:  " + ", ".join(f"{k} ({v})" for k, v in list(analysis["languages"].items())[:8]))
    console.print("Frameworks: " + (", ".join(analysis["frameworks"]) or "none detected"))
    console.print("Test tools: " + (", ".join(analysis["test_frameworks"]) or "none detected"))
    for index, start in enumerate(analysis["start"][:3]):
        mark = "[green]●[/]" if index == 0 else "[dim]○[/]"
        console.print(f"Start: {mark}  {start['command'] or '(already running)'}  →  {start['base_url']}  "
                      f"[dim]{start.get('confidence', '')} · {'; '.join(start.get('evidence') or [start['source']])}[/]")
    runtime = analysis.get("runtime") or {}
    if runtime.get("asset_servers"):
        console.print("Not the app: " + ", ".join(f"port {a['port']} ({a['source']})" for a in runtime["asset_servers"]))
    if runtime.get("confidence") in ("low", "none"):
        console.print("[yellow]Not sure where this app runs. Configure a text model so LeanQA can ask AI, "
                      "or pass --url when running.[/]")
    console.print(f"Routes:     {len(analysis['routes'])}   " + " ".join(r["path"] for r in analysis["routes"][:12]))
    console.print(f"Tests:      {len(tests['e2e_files'])} browser test files → {len(tests['scenarios'])} scenarios imported; "
                  f"{tests['other_files']} other test files")


@app.command()
def doctor(
    project: Path = typer.Option(Path("."), help="The folder agent sessions start in (for the MCP checks)."),
) -> None:
    """Check that everything LeanQA needs is installed and reachable, and why an agent does or does not see its
    MCP server."""
    settings = get_settings()
    ok = True

    def line(good: bool | None, text: str, fix: str = "") -> None:
        nonlocal ok
        mark = "[green]✓[/]" if good else ("[yellow]![/]" if good is None else "[red]✗[/]")
        console.print(f"{mark} {text}" + (f"\n    [dim]{fix}[/]" if fix and not good else ""))
        ok = ok and good is not False

    line(sys.version_info >= (3, 11), f"Python {sys.version.split()[0]}", "Python 3.11 or newer is required.")
    try:
        from playwright.sync_api import sync_playwright

        with sync_playwright() as pw:
            executable = Path(pw.chromium.executable_path)
        line(executable.exists(), "Chromium browser is installed", "Run: leanqa install-browser")
    except Exception as exc:
        line(False, f"Playwright is not usable: {exc}", "Run: leanqa install-browser")
    try:
        settings.home.mkdir(parents=True, exist_ok=True)
        probe = settings.home / ".write-test"
        probe.write_text("ok")
        probe.unlink()
        line(True, f"Data folder is writable: {settings.home}")
    except OSError as exc:
        line(False, f"Cannot write to {settings.home}: {exc}", "Set LEANQA_HOME to a folder you own.")
    with socket.socket() as sock:
        free = sock.connect_ex((settings.host if settings.host != "0.0.0.0" else "127.0.0.1", settings.port)) != 0
    line(free or None, f"Port {settings.port} is {'free' if free else 'in use (LeanQA may already be running)'}",
         "Choose another port with LEANQA_PORT.")
    if not free:
        active = _server_active_runs(settings)
        if active is not None:
            console.print(f"[dim]The server on port {settings.port} has {active} active run(s)"
                          + (": a restart interrupts them; they run on when it starts again." if active else ".")
                          + "[/]")
    command = shutil.which("leanqa")
    line(bool(command) or None, f"leanqa command: {command}" if command else
         f"leanqa is not on PATH; this install runs as: {sys.executable} -m leanqa",
         "Use that form in MCP configs and scripts, or `uv tool install` / `pipx install` LeanQA to get the "
         "leanqa command on PATH.")
    for origin, ids in _shared_origins():
        line(None, f"{len(ids)} projects test {origin}: {', '.join(ids)}",
             "Keep one: `leanqa projects rm <id>` removes the other (its runs and scenarios go with it).")
    from .engine.browser import extension_available

    line(extension_available() or None, "Companion browser extension is bundled" if extension_available()
         else "Companion extension not found (tests still run without it)")
    models = settings.env_models()
    text = [m for m in models if m["kind"] == "text"]
    vision = [m for m in models if m["kind"] == "vision"]
    console.print(f"[dim]AI mode: {settings.ai_mode}. Text model: {text[0]['model'] if text else 'none'}. "
                  f"Vision model: {vision[0]['model'] if vision else 'none (set LEANQA_VISION_API_KEY)'}. "
                  "AI is optional; every check works without it.[/]")
    _check_text_model(settings, line)
    from .ai import ocr

    if ocr.local_available():
        line(True, "Text in images: local OCR (leanqa[ocr]), free and on this machine")
    else:
        line(None, "Text in images: no local OCR; " + ("the vision model reads them (costs tokens)" if vision else
                   "only an agent that views images can read them"), "pip install 'leanqa[ocr]'")
    for tool in ("node", "docker", "git"):
        line(bool(shutil.which(tool)) or None, f"{tool} {'found' if shutil.which(tool) else 'not found (only needed for projects that use it)'}")
    from .doctor import agent_checks
    from .serverlock import log as server_log

    console.print(f"\n[bold]Agent connection[/] (sessions started in {project.resolve()})")
    checks = agent_checks(settings.host, settings.port, project)
    for good, text, fix in checks:
        line(good, escape(text), escape(fix))
    faults = [text for good, text, _ in checks if good is False]
    server_log(settings.home, "doctor: agent connection " + ("ok" if not faults else "faults: " + "; ".join(faults)))
    raise typer.Exit(0 if ok else 1)


@app.command()
def restore(run_id: str = typer.Argument(..., help="The run whose site changes to undo (shared.snapshot).")) -> None:
    """Put a shared site back as it was before a run: its options, and with shared.restore: rows its added rows
    (leanqa.yml shared:, from the state record the run saved). For a restore a stopped run did not finish."""
    from . import projectfile
    from .db import get_db
    from .engine import shared
    from .serverlock import log as server_log

    settings = get_settings()
    db = get_db()
    run = db.get("runs", run_id)
    record_path = settings.artifacts_dir / run_id / shared.STATE_FILE
    if not run or not record_path.exists():
        console.print(f"[red]No state record for run {escape(run_id)} ({record_path}); only runs with "
                      "shared: {snapshot: true} have one.[/]")
        raise typer.Exit(1)
    project = db.get("projects", run["project_id"]) or {}
    options = run.get("options") or {}
    spec = projectfile.from_options(options if isinstance(options, dict) else {}) \
        or projectfile.resolve(project.get("path") or "")  # the declaration the run itself used
    if spec is None or not spec.shared.snapshot or spec.shared.restore == "report":
        console.print("[red]leanqa.yml sets no shared.restore (options or rows): nothing is restored.[/]")
        raise typer.Exit(1)
    record = json.loads(record_path.read_text())
    site = shared.Site(spec.shared, spec.commands.wp, project.get("path"), project.get("base_url") or "")

    def say(message: str, level: str = "info") -> None:
        console.print(("[yellow]" if level == "warning" else "") + escape(message) + ("[/]" if level == "warning"
                                                                                     else ""))

    console.print(f"Restoring the site of run {run_id}: {escape(shared.describe(record['change']))}")
    try:
        done = asyncio.run(site.restore(record["before"], record["after"], say))
    except shared.SharedError as exc:
        console.print(f"[red]{escape(str(exc))}[/]")
        raise typer.Exit(1) from None
    server_log(settings.home, f"restore {run_id}: {json.dumps(done)}")
    console.print(f"[green]✓[/] restored: {json.dumps(done)}")


@app.command("install-mcp")
def install_mcp(
    client: str = typer.Option(CLI_AGENT_ID, show_default=False,
                               help="A client id from --list (the first one listed when left out)."),
    scope: str = typer.Option("project", help="project (a file in the project folder) or user (every folder)."),
    project: Path = typer.Option(Path("."), help="The folder agent sessions start in."),
    stdio: bool = typer.Option(False, "--stdio", help="Have the agent start LeanQA itself instead of connecting "
                                                      "to the running server."),
    print_only: bool = typer.Option(False, "--print", help="Show the entry and where it goes; change nothing."),
    list_clients: bool = typer.Option(False, "--list", help="List the client ids and names, then stop."),
) -> None:
    """Register LeanQA's MCP server with a coding agent in one line: `leanqa install-mcp --list` shows the clients."""
    from . import agents
    from .serverlock import log as server_log

    if list_clients:
        for known_client in agents.CLIENTS:
            print(f"{known_client.id}  {known_client.label}")
        return
    settings = get_settings()
    url = agents.mcp_url(settings.host, settings.port)
    known = agents.BY_ID.get(client)
    if known is None:
        console.print(f"[red]Unknown client {escape(client)}. One of: {', '.join(agents.BY_ID)}.[/]")
        raise typer.Exit(2)
    if scope not in ("project", "user"):
        console.print("[red]--scope is project or user.[/]")
        raise typer.Exit(2)
    if print_only:
        value = agents.entry(known, url, stdio)
        if known.id == agents.CLI_AGENT_ID and scope == "user":
            print(" ".join(agents.cli_agent_add_command(url, scope, stdio)))
        else:
            try:
                where = agents.config_path(known, scope, project.resolve(), Path.home())
            except ValueError as exc:
                console.print(f"[red]{escape(str(exc))}[/]")
                raise typer.Exit(2) from None
            print(f"# {where}")
            print(json.dumps({known.servers_key or "mcp_servers": {agents.NAME: value}}, indent=2))
        return
    try:
        done = agents.install(client, scope, project.resolve(), Path.home(), url, stdio)
    except (ValueError, OSError) as exc:
        console.print(f"[red]{escape(str(exc))}[/]")
        raise typer.Exit(1) from None
    target = done.get("path") or " ".join(done.get("command") or [])
    server_log(settings.home, f"install-mcp: {done['client']} {scope} {done['action']}: {target}")
    if done["action"] == "run this command":
        console.print(f"`{agents.CLI_AGENT_BINARY}` is not on PATH. Run this where it is:\n  {escape(target)}")
    else:
        console.print(f"[green]✓[/] {done['client']} ({scope}): {done['action']} {escape(target)}")
    console.print(f"[dim]{escape(done['note'])}[/]")
    if not stdio:
        console.print(f"[dim]The agent connects to {url}: keep `leanqa up` running.[/]")
    console.print("[dim]Check what the agent will see: leanqa doctor[/]")


def _server_active_runs(settings: Any) -> int | None:
    """How many runs the server on this port is running; None when no LeanQA answers there."""
    import json as _json
    import urllib.request

    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{settings.port}/api/health", timeout=2) as answer:
            return int(_json.loads(answer.read()).get("active_runs") or 0)
    except Exception:
        return None


def _shared_origins() -> list[tuple[str, list[str]]]:
    """Origins that more than one project tests (a second project made for the same address)."""
    from urllib.parse import urlsplit

    from .db import get_db

    by_origin: dict[str, list[str]] = {}
    for row in get_db().query("SELECT id, base_url FROM projects"):
        parts = urlsplit(row.get("base_url") or "")
        if parts.netloc:
            by_origin.setdefault(f"{parts.scheme}://{parts.netloc}", []).append(row["id"])
    return [(origin, ids) for origin, ids in by_origin.items() if len(ids) > 1]


@app.command()
def resume(run_id: str = typer.Argument(..., help="The interrupted run's id.")) -> None:
    """Run on an interrupted run, from where it stopped, on the running LeanQA server."""
    import json as _json
    import urllib.error
    import urllib.request

    settings = get_settings()
    request = urllib.request.Request(f"http://127.0.0.1:{settings.port}/api/runs/{run_id}/resume", method="POST",
                                     data=b"{}", headers={"content-type": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=10) as answer:
            body = _json.loads(answer.read() or b"{}")
    except urllib.error.HTTPError as exc:
        console.print(f"[red]{escape(exc.read().decode(errors='replace')[:300])}[/]")
        raise typer.Exit(1) from None
    except OSError:
        console.print(f"[red]No LeanQA server answers on port {settings.port}. Start it with `leanqa up`: runs a "
                      "stop of the server interrupted run on by themselves.[/]")
        raise typer.Exit(1) from None
    console.print(f"Run {run_id}: " + ("running on from where it stopped (leanqa runs shows it)" if body.get("ok")
                                       else "nothing left to resume"))


def _check_text_model(settings: Any, line: Any) -> None:
    """Ask the cheapest text model one small question of the kind runs ask (is this a sign-in screen?)."""
    from .ai.router import AiRouter
    from .db import get_db

    if settings.ai_mode == "off":
        line(None, "AI is off: unclear sign-in screens are treated as ordinary pages")
        return
    router = AiRouter(settings, get_db())
    models = router.models("text")
    if not models:
        line(None, "No text model: unclear sign-in screens are treated as ordinary pages. Add a cheap one in "
                   "Settings → AI (e.g. gemini-3.5-flash-lite, or a free local Ollama model).")
        return
    prompt = ("Is this web page a sign-in (login) screen?\nAddress: /account/enter\nHeadings: Welcome back\n"
              "Inputs:\n- identifier field (tel): mobile number\nMain button: Send code\n"
              'Answer with JSON only: {"login": true | false}')
    answer = asyncio.run(router.ask_json("doctor", prompt, max_tokens=60, ask_agent=False,
                                         accept=lambda v: isinstance(v, dict) and v.get("login") is True))
    if answer:
        line(True, f"Text model answers correctly (cheapest first: {models[0]['model']})")
    else:
        line(False, f"Text model check failed: {router.explain_failure()}",
             "Configure a model that can follow a JSON format, e.g. gemini-3.5-flash-lite, in Settings → AI.")


@app.command("install-browser")
def install_browser() -> None:
    """Download the Chromium build that LeanQA drives."""
    import subprocess

    raise typer.Exit(subprocess.call([sys.executable, "-m", "playwright", "install", "chromium"]))


@app.command()
def mcp() -> None:
    """Serve MCP over stdio, for agents that start a command instead of connecting to a URL."""
    from .core import LeanQA
    from .mcp.server import build_mcp

    settings = get_settings().model_copy(update={"headless": True})
    panel = f"http://{'localhost' if settings.host == '0.0.0.0' else settings.host}:{settings.port}"
    build_mcp(LeanQA(settings), panel).run("stdio")


@app.command()
def wait(
    run_id: str = typer.Argument(..., help="The run to wait for (from test_website / run_project)."),
    server: str | None = typer.Option(None, help="LeanQA server URL (default http://127.0.0.1:7878)."),
    timeout: int = typer.Option(3600, help="Give up after this many seconds."),
    quiet: bool = typer.Option(False, "--quiet", "-q", help="Do not print progress lines meanwhile."),
) -> None:
    """Block until a run finishes or needs input, then print its report. For agents: run it in the background
    and spend no tokens while the run works. Exit code: 0 passed, 1 problems found, 2 waiting for the agent or the
    user (or paused by a person), 3 timed out, 4 server not reachable, 5 interrupted (resume_run finishes it),
    6 incomplete (no app defect, but some scenarios could not be judged)."""
    raise typer.Exit(asyncio.run(_wait_run(run_id, server, timeout, quiet)))


async def _wait_run(run_id: str, server: str | None, timeout: int, quiet: bool) -> int:
    import time

    import httpx

    settings = get_settings()
    base = (server or f"http://{'localhost' if settings.host in ('0.0.0.0', '::') else settings.host}:{settings.port}")
    deadline = time.monotonic() + max(1, timeout)
    report = ""
    async with httpx.AsyncClient() as client:
        while True:
            hold = int(max(1, min(settings.agent_wait_max_s, deadline - time.monotonic())))
            try:
                response = await client.get(f"{base.rstrip('/')}/api/agent/runs/{run_id}",
                                            params={"wait_seconds": hold}, timeout=hold + 30)
            except httpx.HTTPError as exc:
                print(f"LeanQA is not reachable at {base}: {exc}. Start it with `leanqa up`.", file=sys.stderr)
                return 4
            if response.status_code == 404:
                print(f"run {run_id} does not exist", file=sys.stderr)
                return 4
            report = response.text
            lines = report.splitlines()
            state = next((line.split(":", 1)[1].strip() for line in lines if line.startswith("STATE:")), "done")
            if state.startswith("running") and time.monotonic() < deadline:
                progress = next((line for line in lines if line.startswith("PROGRESS:")), "")
                if progress and not quiet:
                    print(progress, file=sys.stderr, flush=True)
                continue
            print(report)
            return wait_exit_code(report)


def wait_exit_code(report: str) -> int:
    """The exit code `leanqa wait` gives for a report: 0 passed, 1 problems, 2 waits for someone, 3 still running,
    5 interrupted, 6 incomplete. A paused run waits for the person who paused it, so it is 2 and not a problem."""
    lines = report.splitlines()
    state = next((line.split(":", 1)[1].strip() for line in lines if line.startswith("STATE:")), "done")
    if state.startswith("running"):
        return 3
    if state.startswith(("needs_agent", "needs_user", "paused")):
        return 2
    if state.startswith("interrupted"):
        return 5
    outcome = lines[0].split(":", 1)[-1].strip().upper() if lines else ""
    if outcome.startswith("INCOMPLETE"):
        return 6  # nothing failed in the app, but some scenarios could not be judged
    return 0 if outcome.startswith("PASSED") else 1


@app.command()
def version() -> None:
    """Print the version."""
    print(__version__)


if __name__ == "__main__":
    app()
