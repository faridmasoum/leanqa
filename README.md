# LeanQA

**Real-browser web testing with the least possible AI spend.**

[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
[![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue.svg)](pyproject.toml)
[![Tests: pytest + Playwright](https://img.shields.io/badge/tests-pytest%20%2B%20Playwright-green.svg)](tests)
[![MCP server](https://img.shields.io/badge/MCP-server-purple.svg)](docs/agents.md)

LeanQA is an open-source tool for end-to-end testing and browser testing of web apps. It drives a real
Chromium through Playwright, finds defects with local, deterministic checks (accessibility testing with
axe-core, visual regression, broken links and images, console and network errors, layout on phones,
form robustness, security headers), and asks an AI model only when the local method is not
confident, so the cost stays low and is often zero. It comes with a live web panel, a command line for
CI, and an MCP server so your coding agent can use it as its AI testing agent for a few hundred tokens
per test.

![LeanQA panel showing a live test run](docs/images/panel-run.png)

## Why

AI browser agents call a model for every click and every look at the page: slow, costly, and the
result changes from run to run. Classic end-to-end suites are fast and repeatable, but they only check
what someone scripted. LeanQA does the bulk of the work the classic way, in a real browser, with
checks that need no model: it crawls your site, audits every page, attacks your forms and reads your
existing tests. Models are a fallback for the few things code cannot decide, cheapest first, behind a
hard budget per run, and AI can be turned off completely.

| What | Costs | Used for |
|---|---|---|
| Local checks | free | Every check listed below, on every page, in every run. |
| Text model (optional) | only when needed | Turning a journey described in words into steps; finding an element after a redesign when local fuzzy matching was not confident. |
| Vision model (optional) | only when needed | Image questions: confirming a locally suspected blurry image, `ask_vision` steps, and in `full` mode one look per page. |

Paid models stop when a run reaches its budget (default `$0.25`). Local models (Ollama, LM Studio)
cost nothing.

## Quick start

### Option A: one command

macOS / Linux:

```sh
curl -fsSL https://raw.githubusercontent.com/faridmasoum/leanqa/main/install.sh | sh
```

Windows (PowerShell; native Windows is untested, Docker or WSL are recommended):

```powershell
powershell -ExecutionPolicy ByPass -c "irm https://raw.githubusercontent.com/faridmasoum/leanqa/main/install.ps1 | iex"
```

This installs [uv](https://docs.astral.sh/uv/) if needed, the `leanqa` command and its Chromium, then
offers to start the panel at <http://localhost:7878>. Run it again to upgrade.

### Option B: Docker

```sh
git clone https://github.com/faridmasoum/leanqa.git
cd leanqa
docker compose up -d
```

The first start builds the image (about 4 GB). Then open <http://localhost:7878>. Apps on your computer
are reached as `http://host.docker.internal:PORT`. See [docs/docker.md](docs/docker.md).

### Option C: from source (developers)

```sh
git clone https://github.com/faridmasoum/leanqa.git
cd leanqa
make install && make up
```

`make install` creates `.venv` with uv, installs LeanQA in editable mode with the dev tools, and
downloads Chromium. See [CONTRIBUTING.md](CONTRIBUTING.md).

### Once published on PyPI

The package name is reserved for later; it is **not on PyPI yet**. When it is, this will also work:

```sh
uvx leanqa up            # or: pip install leanqa && leanqa install-browser && leanqa up
```

### Your first test in 2 minutes

**In the panel:** run `leanqa up`, open <http://localhost:7878>, add a project (pick its folder, enter
the URL where it runs, or both), then press **Run**. Watch the browser in the live view and the issues
as they appear.

**In the terminal:**

```sh
leanqa run http://localhost:3000
```

**With no app of your own**, test the deliberately buggy demo shop from a clone of this repository:

```sh
python3 tests/fixtures/demo_site/server.py 8765 &
leanqa run http://127.0.0.1:8765 --yes
```

A real run, trimmed:

```text
Explore every page and audit it
    high     Accessibility: Images must have alternative text
    medium   Broken image: hero-missing.png
    medium   Link is broken (404): http://127.0.0.1:8765/sale
    high     Server error 500 on GET http://127.0.0.1:8765/api/items
    high     Uncaught JavaScript exception: undefinedFunctionCall is not defined
    medium   Unrendered placeholder visible to users: {{ company.founded }}
    medium   Right-to-left text is laid out left-to-right
  ✓ crawl {depth: 3, max_pages: 25} visited 7 pages

Phone layout
    medium   Page scrolls sideways on mobile (1046px too wide)
...
Forms survive bad input
    medium   Form “Send message” accepts an invalid email address
    critical Form “Send message” executes injected markup (XSS)
  ✓ fuzz_forms {max_forms: 8} tested 2 forms
...
FAILED  8/8 scenarios, 7 pages, 17 issues, 38s. AI: 0 calls, $0.0000.
```

Step-by-step guide with more output: [docs/getting-started.md](docs/getting-started.md).

## What it checks

All local, no AI. Details, severities and false-positive notes: [docs/checks.md](docs/checks.md).

| Area | Checks |
|---|---|
| Errors | Console errors, uncaught exceptions, crashed tabs, failed requests (4xx / 5xx), requests that never complete; `expect_no_failures` checks named addresses inside a scenario |
| Accessibility | axe-core rules (bundled), keyboard-only navigation, focus traps, missing focus indicators |
| Layout | Sideways scrolling on desktop, tablet and phone; tap targets smaller than 24×24 px on phones |
| Images | Broken, stretched, distorted, oversized and blurry images (local sharpness measure); files too heavy for the size they are shown at, old formats, animated GIFs, pictures with no reserved space, lazy loading in the wrong place; text inside a picture that has no text alternative (read locally with the optional `leanqa[ocr]` extra) |
| Links and SEO | Broken links (checked without your session, and never a link that signs out, deletes or carries a one-time token), missing title / description / viewport meta / h1, soft 404 pages; canonical and Open Graph tags, hreflang, JSON-LD that does not parse, `robots.txt` that blocks the whole site, `sitemap.xml` (on a local address the deployment-only ones are left for the deployed site) |
| HTML | Markup as the server sends it: duplicate ids, a missing doctype, `lang` or charset, misnested or unclosed tags, deprecated elements |
| Security | Missing security headers and recommended ones (Referrer-Policy, Permissions-Policy, ...), weak Content-Security-Policy values, mixed content, password fields without HTTPS, session cookies without `Secure` / `HttpOnly`, SameSite, CORS with credentials, subresource integrity, `target="_blank"` without `noopener`, script injection through forms; a GET-only check that `.env`, `.git`, backup, server-status and phpinfo files are not publicly readable (values are never shown) |
| Text | Mojibake (wrong encoding), right-to-left text laid out left-to-right, unrendered `{{ placeholders }}`, `undefined` / `NaN` |
| Forms | Values in the app's language that fit each field's rules (also those read from your validation code), then one value per rule that breaks it; empty, hostile (script injection) and double submissions; destructive forms are skipped |
| Steps that wait | A disabled main button (read to the end, tick every item, add an entry, answer) is enabled the way a person would, then pressed, so the pages behind it are tested |
| Behaviour | State a reload loses (`reload_keeps`, opt-in per scenario), unknown-address (404) handling, first render on a slow network, back / forward / reload, links that do nothing when clicked, app routes that fail when reloaded or shared; opt-in `flicker`: headings and status lines that go blank while a click loads the next screen |
| API | The app's own API calls, seen from the pages: leaked stack traces, SQL errors and server paths, secrets in JSON answers (password hashes, keys, card numbers), invalid JSON, errors reported with HTTP 200, slow calls, the account's data served without sign-in; with your consent, a broken JSON body to each write endpoint (a crash instead of 400 is reported). Documented endpoints (OpenAPI / Swagger) that no page called are listed as untested; observed JSON answers checked against the OpenAPI schema, GraphQL errors and open introspection, endpoints that fail in many calls, and a per-endpoint table in the summary |
| WebSocket | Connections on the app's own host that cannot open, close abnormally (server error, lost connection, protocol error) or send error frames |
| Performance | Largest contentful paint, first contentful paint, total blocking time, interaction to next paint, layout shift, time to first byte, page weight (timings from a local development server such as `php -S` are reported as information only). A timing is filed only after it was measured again (the median decides), and as information while the machine is busy. Your own `budgets:` per metric and path; `throttle` a scenario to a slow network or CPU; opt-in `offline`, `unused_code` (JS and CSS loaded but not run) and `memory` (growth on repeated visits) |
| Dialogs | Install prompts, cookie banners, newsletters, tours and error dialogs are named, reported once and closed so the page under them is tested; unknown ones go to a text model or are flagged |
| Network | Every request of the run is logged (`network.jsonl`, a HAR file with `capture_network: full`): text sent uncompressed, static files without caching, slow first bytes, redirect chains, the same request three times, images heavy on the wire, a page made mostly of third-party bytes; API endpoints with p50 / p95 timings and error counts in the summary |
| Visual regression | Screenshots compared with accepted baselines, with a diff image |
| Load and stress | Many simulated visitors at once: `smoke`, `load`, `stress` (step up until a threshold breaks: the breaking point), `spike` (and the recovery time), `soak` (slowing down over time) and `burst` (the same request at the same instant: races and double submissions). Percentiles per second, the rate at which HTTP 429 starts and which proxy sent it, optionally what a real browser page feels under that load |
| Your journeys | YAML scenarios with assertions, and your existing Playwright / Cypress / Selenium / WebdriverIO tests, translated; steps for cookies and storage, console errors, downloads and a local Mailpit or MailHog inbox (`mailbox`) |

### Used like a person would

LeanQA does not teleport through your app. The mouse moves to what it clicks, pages scroll with the wheel,
and pages are opened by **clicking the link that leads there** instead of typing the address. Some
front-end frameworks only react to real pointer and wheel events, and client-side routers only run
their route code on a click. A move takes about a quarter of a second, so runs stay quick. When no link
to a page is on screen, LeanQA goes back to the page where it found the link and clicks it there; only
pages with no link at all (routes read from your code, the start page) are opened by address.

Both are on by default and can be turned off globally (Settings → General) or per project (project
Settings → “This project only”, or an agent's `update_project_settings`): `real_input` (mouse and
wheel) and `click_links` (open pages through their link).

### Coverage you can trust

Every report says what was **not** checked as clearly as what was. For each page: how it was opened
(click or address), which checks ran, and which did not and why (a page limit, a denied permission, a
client-side route with no load timings to measure). A report ends with `SCOPE COMPLETE` or
`SCOPE INCOMPLETE`, and `get_coverage(run_id)` lists every gap. Silence never means “fine”: a role whose
sign-in was blocked (a captcha) is reported as **NOT TESTED** with its skipped scenarios, and a check asked
for by name that ran on no page is named with its reason. An unknown check name is left out with the closest
known one, and the rest run. Findings in the
header, navigation or footer every page shares are reported once for the site, a finding seen after a click
names that click, and when some elements of an issue were fixed since the last run the report says how many
remain.

A `url` with a path opens that page first: the pre-flight and the sign-in check look at it, not the front page,
also when sign-in was skipped or declined. If no scenario ever opened it, the run ends `incomplete` and the report
has a `NOT OPENED:` line with the reason. This does not apply when only your own scenarios run. Time spent waiting
for a sign-in answer, a permission, the coding agent or a pause is shown apart from testing time: the panel reads
"Testing … · Waiting …", and the final report says "(of which … waiting for an answer)".

## How AI is used (and how little)

AI mode is `minimal` by default; `off` never calls a model, `full` adds one vision look per page.
When a question really needs a model, LeanQA climbs a ladder and stops at the first useful answer:

1. **Cache**: the identical question was answered before. Free.
2. **Your models, cheapest first**: any OpenAI-compatible endpoint (Gemini, OpenAI, OpenRouter, Groq,
   Mistral, DeepSeek, or a local Ollama / LM Studio). The next model is tried only when an answer is
   unusable.
3. **The coding agent that started the run**: a typed request (a question, a test account, a database
   query), only for what it declared it can do, at most 8 per run.

A hard budget per run stops paid models. With no model configured, everything else still works: the
panel shows a notice with a link to add one, and the few decisions LeanQA cannot make alone (an unclear
sign-in screen, an unknown dialog, values a form keeps refusing, a question about a screenshot for agents
that can view images) go to the coding agent that started the run, up to 20 per run, instead of being
skipped. The agent is also told, once, to suggest a cheap or local model to its user, because every
answer LeanQA gets from its own model is a request the agent does not pay for.

```sh
# .env (copy .env.example). Everything is optional.
LEANQA_AI_MODE=minimal          # off | minimal | full
LEANQA_AI_BUDGET_USD=0.25       # hard cap per run
LEANQA_VISION_API_KEY=...       # enables the default vision model, gemini-3.5-flash-lite
```

What is sent to a model, and what never is (your source code is never sent): [docs/ai.md](docs/ai.md).

## Use it from your coding agent

LeanQA is an MCP server on the same port as the panel: `http://localhost:7878/mcp` (streamable HTTP),
or `leanqa mcp` over stdio. Cursor, Windsurf, VS Code (Copilot agent mode), Codex CLI, Gemini CLI and
any MCP-capable agent can use it. Register it in one line, in the folder your agent sessions start in:

```sh
leanqa install-mcp --list              # the supported clients: id and name
leanqa install-mcp                     # the first client listed (.mcp.json); --scope user for every folder
leanqa install-mcp --client ID         # another client, ID from the list; --stdio to have the agent start it
```

If the agent does not list LeanQA's tools, `leanqa doctor` says why and prints the command that registers it (server not running, another program on
the port, no config entry for that folder, a wrong port, a command-line agent approval still pending or declined).

The agent's workflow:

1. `connect(project_path, url, capabilities)` once, then `test_website(url, goal)`, with its own
   `scenarios` for a specific journey. A goal that describes a journey is planned as one (with no text
   model, the agent gets a scenario stub written from it); addresses it names (`/public/v1`) are checked
   with `expect_no_failures`; a goal that names nothing known audits only the start page. A goal about
   public pages asks for no account and no form permission. A project is bound by its folder: another
   checkout once served at the same URL gets a project of its own, so each run reports the commit of the
   folder you named;
2. every report has a `STATE` and a `NEXT` line, and `PROGRESS` (percent and time left) while the run is going; `wait_run` holds until
   the run finishes or needs the agent, so waiting costs no tokens (`leanqa wait RUN_ID` from a shell);
   a failed call ends with `CODE:` and `NEXT:`, which say what was wrong and what to call instead, and
   `get_guide()` gives the agent short how-to topics with real replies, so it needs no other documentation;
3. LeanQA hands the agent only what it cannot do itself (a test account, a code in the database), as a
   `REQUEST #id` answered with `answer_request`. A sign-in screen it has no details for is a `SIGNIN #id`
   (`answer_signin`; the two answer tools take each other's requests). A test account the agent gives is
   kept for the project once it signs in, so the next run does not ask. A run an agent started does not
   interrupt you: no desktop notification, no prompt popping up in the panel. Its requests stay listed
   there, so you can still answer one yourself;
4. `get_issue(id)` for details, fix the code and run again. `get_run_summary(run_id)` gives the run as
   JSON and lists `app_defects` apart from `scenario_problems` (a scenario that cannot run as written),
   so a mistake in a scenario is not taken for a bug in the app.

**Load and stress tests over MCP.** `start_load_test(project_id, kind="stress", users=100, paths=[...])`
starts one as a normal run; `get_load_stats(run_id)` shows the live numbers (visitors, requests per second,
p50/p95/p99, failures, 429s, stage); `adjust_load(run_id, users=, rps=, extend_s=, next_stage=)` changes it
while it runs; `pause_run`, `resume_run` and `cancel_run` work as for any run. Load goes only to this machine
and private networks unless the host is in `load.allow_hosts` or the user confirmed it, only `GET`/`HEAD`
without consent, and never to a sign-out or token-carrying link. `get_load_test_format` explains each kind.
A load test can also be started from the project page in the panel (the "Load test" button).

**Passwords stay out of files.** A role's password comes from `signin.env_file` (a git-ignored
`NAME=value` file read when a run starts), from the `secrets` argument of `run_project` / `test_website`
(kept in memory for that run only), or from the environment; scenarios write `${NAME}`. Every value is
redacted from reports, events and screenshots' labels.

**WordPress.** A plugin or theme folder is recognised as such: no `npm start`, admin pages from
`add_menu_page` / `add_submenu_page`, REST routes from `register_rest_route`, completed from the live site's
REST index and admin menu (routes and screens registered in loops too), `signin.preset: wordpress`, and an
access matrix over the plugin's REST routes (`api_access`: signed out, lower roles, missing or wrong nonce).
A captcha on sign-in is reported as such and that role's scenarios are skipped.

**Each role is who it claims to be.** Between roles LeanQA signs out (`signin.logout_url`), clears cookies and
storage on every origin the run used and opens a fresh tab. After signing in it checks the account: the answer of
`identity_url` (or a current-user endpoint such as `/api/user`) must name the role's own account. A role signed in
as someone else fails, its scenarios are listed as not reached, and the run cannot pass. Redirects to sign-in for
pages a role may not open are a note, not an issue.

**Only the project's own issues count.** `scope.scripts` (the project's scripts) and `scope.selectors` (what it
draws) decide what is the project's: every issue carries `origin` (`own`, `third_party` or `site`) in every
export, and only `own` issues decide pass/fail. Other plugins, the theme and trackers are listed after
the project's own, each marked `counted: false` with the reason, so a tracker's `high` is not read as the project's.

**Testing one part, exactly.** When a user asks to test only a page, a feature or a component, the agent
passes `paths`, `checks`, `selector` and `follow_links`:

```text
test_website(url="http://localhost:3000", paths=["/checkout"], checks=["forms", "a11y", "api"],
             selector="#payment-form")
```

Nothing outside those paths is opened, exactly those checks run, and accessibility, clicks and forms
stay inside the component. `checks=["scenarios"]` runs only the scenarios given, with no audit at
all. `get_capabilities` lists every check and, just as plainly, what LeanQA does
not test, so an agent never reports something as tested that was not.

Two more parameters narrow a run. `signin="skip"` never signs in and never asks for an account, so pages behind
sign-in are reported as not tested; `signin="ask"` asks when a page needs an account, whatever the goal says.
`skip_checks=["forms", "clicks"]` leaves the named checks out, applied after `checks`, the defaults and what the
goal adds; an unknown name is reported, not ignored. What a goal rules out is honoured: "skip sign-in" or
"public pages only" mean `signin="skip"`, and "do not submit or fuzz forms" or "read-only" plan no forms check.
A negated phrase is read as what it rules out.

**Everything a person does is reported.** Pausing, resuming or cancelling from the bar or the panel,
closing the test window, hiding the bar, allowing or refusing something, answering a request or giving
sign-in details in the panel, changing settings mid-run: each appears in the next report under
`USER ACTIONS` (who, where the run was, what it changes in the results), and `wait_run` returns at once
so the agent can tell its user. The agent is told never to undo these or restart the run on its own.

**Looking inside a page.** `inspect_page(url)` is one read-only look with what a browser's developer tools
show: structure, speed numbers, every request, console messages, cookie and storage names (never values), and
files with the markup, the visible text, the accessibility outline and a screenshot. `get_artifact(run_id, name)`
reads any run's files through the server, screenshots as images. A failed step and an issue keep the page's
markup too, so the agent reads the HTML behind a defect, not only a picture of it.

**Settings per project.** `get_settings(project_id)` shows every setting with its value and where it comes
from (project, global, default); `update_project_settings(project_id, {...})` changes one project only:
AI mode and budget, requests to the agent, pace, which checks run, real input, link clicking, timeouts,
the bar, the window. Settings that let LeanQA do more to the app (`allow_destructive`) need the user's
confirmation.

The protocol in full: [docs/protocol.md](docs/protocol.md).

For runs that need nobody, commit a `leanqa.yml` (`leanqa init <folder>` writes one from the code): it
declares how to start the app on a throwaway database, test accounts per role read from environment
variables, the hosts the browser may reach, routes with parameters and the minimum severity to
report. Then one `run_project` call starts the app, tests public and signed-in pages, stops the app
and returns only what is new since the accepted baseline. See [docs/project-file.md](docs/project-file.md).

Measured on the demo site: an agent-written login journey ran in 4 to 5 seconds, used 0 AI calls,
and the report the agent received stayed under 800 characters, coverage line included. Agents without MCP can call
`POST /api/agent/test` and read `/llms.txt`. Config for every agent, the tool list and a snippet for
your `AGENTS.md`: [docs/agents.md](docs/agents.md).

## Scenarios

A user journey is a short YAML file with targets people can read:

```yaml
name: Sign in
steps:
  - goto: /login
  - fill: {target: {label: Username}, value: demo}
  - fill: {target: {label: Password}, value: demo123}
  - click: {role: button, name: Sign in}
  - expect_url: /dashboard
  - expect_text: Welcome back
```

Every page the journey reaches is audited automatically. When a target stops matching after a
redesign, LeanQA **heals** it locally by fuzzy-matching the page's interactive elements, remembers the
heal for next time, and tells you to update the scenario. A heal never changes the kind of control: a
`fill` only lands on a field, a `select` on a select list, a `check` on a checkbox or radio; checks
(`expect_*`) are never healed. A scenario that signs in by itself sets `signed_in: false`, because LeanQA
otherwise signs in once before the scenarios. You can also record scenarios with the
companion extension, and export all of them as a plain pytest + Playwright file
(`GET /api/projects/{id}/export.py`), so there is no lock-in. Beyond clicks, a scenario can expect a status
(`goto: {path: /settings, expect_status: 403}`), send HTTP requests with the role's session and save values from
the answer (`request`), fill fields inside iframes (`frame:`), and pay with Stripe test cards on test-mode pages
(`stripe_test_pay`). Widgets drawn in an open shadow root (a chat widget, a web component) are reached by every
target and text check, and an SPA route that moves after loading is waited for (`wait_until: {settled: true}`).
A journey whose last click or fill is not followed by a check is reported as **incomplete**, not passed.
A check a model wrote, in a journey LeanQA planned from a goal, counts as an app defect only once it has held
before; until then a failure is an **unverified expectation**. An `expect_url` waits for client-side redirects to
finish, so assert the address as it is after them.
A check that something is gone can require it to stay so (`stable_ms`), for screens that blank while they load;
when such a check passes while the page is still loading, the report says so. `get_run_summary` lists every
screenshot of the run with its file path.
Each run starts with clean browser storage, and `fresh: true` gives one scenario a new tab with nothing stored
(a chat that remembers the last conversation). A text check whose only match is the message the scenario typed
is reported as weak evidence. A gateway or tunnel error on `goto` is tried once more and, if it stays, is
reported as an **environment** problem, not an app defect. Scenarios given to `test_website` run once unless
`save_scenarios: true` keeps them in the project.
Full format: [docs/scenarios.md](docs/scenarios.md).

## Works with your stack

LeanQA tests anything that runs in a browser. When you also give it the project folder, it reads the
code without AI to find the start command and port, the routes and your tests:

- **Languages**: detected by file type; code outline with tree-sitter grammars for 300+ languages.
- **Frameworks**: Next.js, React, Vue, Nuxt, Angular, SvelteKit, Astro, Remix, Express, NestJS, Django,
  Flask, FastAPI, Laravel, Symfony, Rails, Sinatra, Spring Boot, ASP.NET Core, Gin / Echo / chi / Fiber,
  Actix / Axum / Rocket, Phoenix, and more.
- **Browser tests translated into scenarios**: Playwright (JS / TS / Python), Cypress, Selenium,
  WebdriverIO. Unit and API test names are kept as hints.

```sh
leanqa analyze path/to/project
```

## Command line

| Command | What it does |
|---|---|
| `leanqa up [--port N] [--no-open]` | Start the panel, the API and the MCP endpoint. |
| `leanqa run <folder-or-url> [--url URL] [--goal "..."] [--ai off\|minimal\|full] [--headed] [--yes] [--signin skip\|ask] [--skip-check NAME] [--json] [--report file.html\|.xml\|.json]` | Test once in the terminal. Exit code 1 when the run fails: use it in CI. `--signin skip` never signs in, `ask` asks whenever a page needs an account. `--skip-check NAME` leaves a check out (repeat it for more). |
| `leanqa run <folder> --fail-on high [--changed f1 f2 \| --since main] [--only-changed] [--unattended] [--settings '{"forms": {"submit": true}}']` | Exit 1 only for new issues at that severity or worse, 2 when the app could not start. |
| `leanqa init <folder> [--force]` | Write a `leanqa.yml` suggested from the project's code. |
| `leanqa baseline accept\|clear <folder> [--run RUN_ID]` | Accept a run's issues as known, or forget them. |
| `leanqa run ... [--secret NAME=value] [--env-file .leanqa.env]` | Sign-in values for this run only, never stored. |
| `leanqa load <folder-or-url> [--kind smoke\|load\|stress\|spike\|soak\|burst] [--users N] [--duration S] [--path /p] [--p95 MS] [--errors 0.01] [--profile NAME] [--yes]` | Run a load or stress test. Exit 1 when a threshold broke, 2 when it could not run. |
| `leanqa analyze <folder> [--json]` | Describe a project: stack, start command, routes, tests. |
| `leanqa projects list` / `leanqa projects rm <id>` | List the projects LeanQA knows, or delete one (with its runs and scenarios) that was left on a wrong address. |
| `leanqa doctor [--project PATH]` | Check the installation (also: where the command is, active runs, addresses with two projects) and why an agent does or does not see the MCP server. |
| `leanqa install-mcp [--list] [--client ID] [--scope project\|user] [--stdio] [--print]` | Register LeanQA's MCP server with a coding agent. |
| `leanqa restore RUN` | Put a shared site back as it was before a run (`shared.restore` in `leanqa.yml`). |
| `leanqa resume RUN` | Run on an interrupted run on the running server (a server stop's runs resume by themselves). |
| `leanqa install-browser` | Download the Chromium LeanQA drives. |
| `leanqa mcp` | Serve MCP over stdio. |
| `leanqa version` | Print the version. |

The `leanqa` command is on your `PATH` after the install script (`uv tool install`; `pipx install leanqa`
works too). If a new terminal does not find it, run `uv tool update-shell`. Installed only in a project's
virtual environment, it runs as `.venv/bin/python -m leanqa`. `connect` prints the exact command line for the
agent's shell.

Reports: self-contained HTML (screenshots embedded), JUnit XML, JSON. A run fails when a scenario fails
or a critical or high issue is found. It is `incomplete` when nothing failed but a scenario ends on an action
nothing checked.

## Configuration

Everything is optional. The most useful settings (environment variables or `.env`):

| Variable | Default | Meaning |
|---|---|---|
| `LEANQA_PORT` | `7878` | Port of the panel, API and MCP endpoint. |
| `LEANQA_HOME` | `~/.leanqa` | Data folder. |
| `LEANQA_HEADLESS` | `false` | Hide the browser window (the live view still works). |
| `LEANQA_AI_MODE` | `minimal` | `off`, `minimal` or `full`. |
| `LEANQA_AI_BUDGET_USD` | `0.25` | Hard AI budget per run. |
| `LEANQA_TEXT_MODEL` / `_BASE_URL` / `_API_KEY` | (none) | A text model on any OpenAI-compatible endpoint. |
| `LEANQA_VISION_API_KEY` | (none) | Key for the vision model (default `gemini-3.5-flash-lite`). |
| `LEANQA_MAX_PARALLEL` | `2` | Runs that may use a browser at the same time. |
| `LEANQA_REAL_INPUT` | `true` | Move the mouse and scroll with the wheel like a person (`false`: instant clicks). |
| `LEANQA_CLICK_LINKS` | `true` | Open pages by clicking their link (`false`: open every page by its address). |
| `LEANQA_LOCK_INPUT` | `true` | Keep the visible test window watch-only during a run (`false`: your mouse and keyboard reach it). |
| `LEANQA_NOTIFY` | `true` | Desktop notification when a run you started waits for you (runs an agent started never notify). |
| `LEANQA_AGENT_MAX_QUESTIONS` | `8` | Requests to the coding agent per run (20 when no model is configured). |

Each project can override most of these for itself, in its Settings tab or through MCP
(`update_project_settings`).

All variables, project settings and the data folder layout: [docs/configuration.md](docs/configuration.md).
HTTP API: [docs/api.md](docs/api.md); `GET /api/runs/{id}/issues` returns a run's issues as JSON (id, severity,
rule, url, selector, role, evidence), the same as `list_issues(run_id, format='json')`.

**Every run names the build it tested**: `app.version_url` or `app.version_command` in `leanqa.yml`, else the
project's git commit, and the assets fingerprint (a hash of the bundler's manifest, else of the start page's
assets), so a rebuild on the same commit is another build. It is shown in the first lines of every report, so a
result can be tied to the code it came from.

## Permissions and safety

- **Asks before side effects.** Before starting your app with a shell command, and before submitting
  test data into forms, LeanQA asks in the panel: *Allow once*, *Always allow for this project*, or
  *Deny*. `leanqa run --yes` and the agent parameter `approve_side_effects` pre-approve. One rule decides:
  a value declared in `leanqa.yml` (`forms.submit`, `app.manage`) always wins; `approve_side_effects`
  answers only what the file leaves open; an unattended run answers the rest with “no”. Without
  `approve_side_effects`, no forms check is planned unless the caller names it, and the plan note says so.
  A declined permission is asked once and announced once per run: the same question gets the same answer for
  the rest of the run.
- **Unapproved runs change no data with their own clicks.** Without `approve_side_effects` (and without a yes
  to the forms permission), the click exploration skips buttons whose label says they change data in one click
  (Mark done, Approve, Save, Send, Submit and similar), and holds back any POST, PUT, PATCH or DELETE its own
  clicks start. Sign-ins, analytics beacons and writes the page sends while loading pass. Steps of a scenario
  you wrote run as written; in a scenario a model wrote, such a click is skipped. The report lists what was
  held back (`WRITES HELD BACK:`). The rule for destructive-looking controls (`allow_destructive`) is separate
  and unchanged.
- **Never signs itself out.** Links that sign out, delete, or carry a nonce or CSRF token are never
  opened by the crawler, the link checker or a load test; `routes.exclude` applies to all three, and
  `audits.links: false` turns the link checker off. If the session still ends, the result says so and
  names the last request before it.
- **A crashed page fails its step.** An uncaught error from the app's own scripts, or an empty main area
  after a page load, fails the scenario even when the step's own check passed.
- **Destructive forms are skipped** (delete, pay, checkout, ...) unless the project allows them.
- **Settings and identifiers are left alone.** Forms that edit a slug, domain, handle, API key or the current
  password, and forms on settings, profile or account pages, are never submitted (`forms.protect`, on by
  default), so one run cannot break the next (a shop address that suddenly answers 404).
- **Every write is listed.** Each POST, PUT, PATCH and DELETE a run sends to the app is in the report, with its
  status, role, scenario and the action that sent it.
- **Runs survive a server restart.** One server runs per data folder (a lock file). A run that was active when
  the server stopped is `interrupted`, keeps its finished scenarios, and `resume_run` runs only the rest. A run
  ends with one word everywhere: `passed`, `failed`, `interrupted` or `cancelled`.
- **Browser prompts never block a test.** Camera and microphone (with fake devices), geolocation,
  clipboard and notifications are pre-granted inside the test browser only.
- **The test window is watch-only during a run.** Your mouse, wheel and keyboard do not reach its tab,
  so they cannot disturb the test; the page looks the same. Pause the run in the panel to use it; it is
  yours again when the run ends (`LEANQA_LOCK_INPUT=false` turns this off).
- **Local only.** The server listens on 127.0.0.1, checks the `Host` header (DNS-rebinding protection)
  and refuses state-changing requests from other websites, because it can start processes. There is
  no login: do not expose the port to a network. See [SECURITY.md](SECURITY.md).
- **One browser window per project, one tab.** Each project gets its own Chromium window (its own
  profile, with the companion extension) on its first run, and keeps it open between runs; every
  scenario reuses the same tab, so testing does not keep opening windows or pulling focus. Runs of the
  same project take turns; between runs the window says which project it belongs to. Tabs the app
  itself opens are noted and closed, and a recorded video runs in a hidden browser. `LEANQA_CDP_URL`
  attaches to your own Chrome instead (one context per project); `LEANQA_HEADLESS=true` (Settings →
  “Hide the Chrome window”) hides the windows entirely.
- **A calm start.** The window opens at its final size (no resize jump), the start page is loaded once
  for the pre-flight and the sign-in check together (the page `url` names, else the front page) and stays on
  screen (no blank flashes), and the bar appears with the first page, then again at once on every page load.
- **A testing bar in the page.** While a run uses the window, a bar along the bottom shows the
  progress, the scenario and step, and the time left, with Pause / Resume, Cancel and Hide buttons.
  The buttons only take clicks after you move the mouse over the bar, so they never catch the test's
  own clicks. While the window is watch-only the bar says “view only” instead: pause or cancel in the
  panel, and its buttons work again while the run is paused. Hide it (or turn off Settings → “Show the
  testing bar”) to see progress only in the panel. Closing the window during a run pauses the run
  instead of opening a new window. The coding agent that started the run is told about each of these
  (see “Everything a person does is reported”) and asked to do nothing on its own; the run waits for you.

## Limitations

- Chromium only; Firefox and Safari (WebKit) engines are not supported yet.
- The panel is in English only.
- Translation of existing test suites is conservative: statements it does not understand are skipped.
- Heuristic checks (blurry images, form validation, focus indicators) can report false positives; they
  are labelled low severity.
- Not tested: the project's own unit tests, business rules nobody wrote down as a
  scenario, authorization between two accounts unless two roles are declared and a scenario checks it,
  and API endpoints no page calls (listed as untested when the app serves an OpenAPI description).
- A person's own clicks and typing in the test window cannot be told apart from LeanQA's, so they are
  not reported as user actions; pausing first is the reliable way to take over.
- In Docker, LeanQA cannot start an app that lives on your computer (it tests the URL you give it), and
  the browser runs headless (the panel's live view still shows it).
- The panel has no authentication. It is a local tool: do not expose its port to a network.
- Windows is supported through Docker or WSL; native Windows is untested.

## FAQ

**Does it need an API key?**
No. Every check runs without AI. A key (or a local model) only adds the few AI-assisted features:
journeys described in words, hard selector heals, image questions.

**Does my code leave my machine?**
No. LeanQA reads your project folder locally. If you configure a hosted model, what is sent is small and
specific: element labels for a heal, a short project brief (frameworks, route paths, page titles, test
names) for planning, and downscaled screenshots for image questions. Source files are never sent. With
`LEANQA_AI_MODE=off` nothing is sent anywhere. Details: [docs/ai.md](docs/ai.md).

**Can it test a site that needs a login?**
Yes, without writing steps. When a page sends LeanQA to a sign-in screen (email or username and password,
or phone number and a one-time code), it recognises the screen, signs in, and tests the pages behind it.
On an app running on your machine it first tries the accounts and the fixed development code written
in your seeders, config and tests. Details it still does not know are asked for while the run is going:
the panel opens the prompt by itself with a desktop notification, the terminal prompts, or agents get
`answer_signin` (a run an agent started does not notify you: the agent answers). Put them in the
project's settings (or `LEANQA_SIGNIN_USER` /
`LEANQA_SIGNIN_PASSWORD`) to never be asked. An account an agent gave that let LeanQA in is kept for
the project. For admin areas with mandatory two-step verification, give the authenticator secret as
`LEANQA_SIGNIN_TOTP_SECRET` (or a role's `totp_env`): LeanQA makes a fresh code at each sign-in. A
scenario that signs in itself can set `signed_in: false`. Use a test account. See
[docs/scenarios.md](docs/scenarios.md#signing-in).

**Can I use it in CI?**
Yes. `leanqa run http://localhost:3000 --yes --report results.xml` exits with code 1 when the run fails
and writes JUnit XML that CI systems understand. Run `leanqa install-browser` (on Linux CI, also
Playwright's system libraries) first, and start your app before the run.

**How is this different from Playwright codegen?**
Codegen records a script; you still decide what to check and maintain it when the page changes. LeanQA
uses Playwright underneath, checks every page it visits for dozens of problems you did not script, heals
targets that changed, and still exports plain Playwright code if you want to leave.

**How is it different from AI browser agents?**
They ask a model what to do at every step. LeanQA decides locally and repeatably, and asks a model only
for the rare cases code cannot settle, within a budget. The same run gives the same result.

**Can I use local models?**
Yes. Any OpenAI-compatible server works; Ollama and LM Studio on `localhost` need no key and cost
nothing. See [docs/ai.md](docs/ai.md#ollama-local-free).

**Where is my data stored?**
In `~/.leanqa` (`LEANQA_HOME`): a SQLite database, screenshots and visual baselines. In Docker, in the
`leanqa-data` volume. There is no LeanQA service and no telemetry. Apart from the sites you test and the
models you configure, the only downloads are Chromium (at install) and tree-sitter grammars for the
code outline (fetched on first use).

**How do I update or uninstall?**
Installed with the script: run it again to update; `uv tool uninstall leanqa` to remove, and delete
`~/.leanqa` to remove your data. Docker: `git pull && docker compose up -d --build` to update,
`docker compose down -v` to remove the container and its data.

## Contributing

Contributions are welcome: new checks, framework detectors, test translators, fixes for false
positives. Start with [CONTRIBUTING.md](CONTRIBUTING.md). Report security problems privately as
described in [SECURITY.md](SECURITY.md). What changed in each version: [CHANGELOG.md](CHANGELOG.md).

## License

[MIT](LICENSE)
