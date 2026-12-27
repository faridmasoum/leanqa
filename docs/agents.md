# Using LeanQA from a coding agent

A coding agent that drives a browser itself spends model tokens on every step. With LeanQA it makes
one tool call, LeanQA does the browsing and the checking locally, and the agent gets back a short
plain-text report. Measured on the bundled demo site: an agent-written login journey ran in 3 to
3.5 seconds, used 0 AI calls, and the report returned to the agent was 324 characters:

```text
Run 469420e612c7: PASSED in 3s. Scenarios: 1/1 passed. Pages: 2. Issues: 2 (1 low, 1 info). AI: 0 calls, $0.0000.
Panel: http://127.0.0.1:7878/runs/469420e612c7
Issues (2 of 2, worst first):
[low] seo: Page has no meta description (/login) #cf9e58ac0cde
[info] security: 3 security headers are missing (/login) #8535023c6c32
```

Any MCP-capable agent can connect, for example Cursor, Windsurf, VS Code (Copilot agent mode), Codex CLI
and Gemini CLI.

## Connect

Start LeanQA first (`leanqa up`, or Docker). The MCP endpoint is on the same port as the panel:

```text
http://localhost:7878/mcp        (MCP streamable HTTP)
```

For agents that start a command instead of connecting to a URL, `leanqa mcp` serves MCP over stdio.
In stdio mode LeanQA runs inside the agent's process (headless), using the same data folder.

MCP configuration formats change between agent versions. The snippets below follow each vendor's
documentation at the time of writing; if one does not work, check your agent's MCP documentation.

### One line: `leanqa install-mcp`

Run it in the folder your agent sessions start in:

```sh
leanqa install-mcp --list                           # the supported clients: id and name
leanqa install-mcp                                  # the first client listed, this folder (its project file)
leanqa install-mcp --scope user                     # the same client, every folder (runs its own `mcp add`)
leanqa install-mcp --client ID                      # any other client, with ID taken from the list
leanqa install-mcp --stdio                          # the agent starts LeanQA itself
leanqa install-mcp --print                          # show the entry, change nothing
```

It merges LeanQA's entry into the agent's config file (other servers are left as they are; the file is copied
once to `<name>.leanqa-backup` first). Agents read MCP servers when a session starts: start a new session
afterwards.

### When the agent does not see LeanQA

`leanqa doctor` ends with an "Agent connection" part, for the folder you run it in (or `--project PATH`):

- whether LeanQA answers on its port, or another program holds the port;
- whether `POST /mcp` answers `initialize`;
- every agent config that names `leanqa` for sessions in that folder (the CLI agent's `.mcp.json` and
  its user config file, Cursor, VS Code, Windsurf, Codex, Gemini), the port it points at, and a stdio command that
  is not on `PATH`;
- for the CLI agent, whether the project's `.mcp.json` entry was approved, declined
  (the doctor prints the client's own command that resets it) or not yet asked.

Each fault comes with the line that fixes it. The MCP tool `doctor(project_path?)` and `GET /api/doctor` give
the same checks.

### CLI agent

`.mcp.json` in your project (`leanqa install-mcp` writes it), or for every folder the client's own
`mcp add --transport http --scope user leanqa http://127.0.0.1:7878/mcp` (`leanqa install-mcp --scope user
--print` shows the full command):

```json
{"mcpServers": {"leanqa": {"type": "http", "url": "http://127.0.0.1:7878/mcp"}}}
```

The client's own `mcp list` shows what a session in that folder sees.

### Cursor

`.cursor/mcp.json` in your project (or `~/.cursor/mcp.json` for all projects):

```json
{"mcpServers": {"leanqa": {"url": "http://localhost:7878/mcp"}}}
```

### Windsurf

`~/.codeium/windsurf/mcp_config.json` (typical location; newer releases of the editor may use a
different path, so check its MCP settings page):

```json
{"mcpServers": {"leanqa": {"serverUrl": "http://localhost:7878/mcp"}}}
```

### VS Code (Copilot agent mode)

`.vscode/mcp.json` in your project:

```json
{"servers": {"leanqa": {"type": "http", "url": "http://localhost:7878/mcp"}}}
```

### Codex CLI

```sh
codex mcp add leanqa --url http://localhost:7878/mcp
```

or in `~/.codex/config.toml`:

```toml
[mcp_servers.leanqa]
url = "http://localhost:7878/mcp"
```

### Gemini CLI

`~/.gemini/settings.json` (or `.gemini/settings.json` in a project). Gemini CLI uses `httpUrl` for
streamable HTTP:

```json
{"mcpServers": {"leanqa": {"httpUrl": "http://localhost:7878/mcp"}}}
```

### Any agent, over stdio

```json
{"command": "leanqa", "args": ["mcp"]}
```

If the agent does not find `leanqa` on its `PATH`, use the full path (`which leanqa` prints it). When LeanQA is
installed only in a project's virtual environment, run it through that environment's Python
(`leanqa doctor` prints the exact form):

```json
{"command": "/path/to/project/.venv/bin/python", "args": ["-m", "leanqa", "mcp"]}
```

## Tools

| Tool | What it does |
|---|---|
| `connect(project_path?, url?, capabilities?, context?, agent_name?)` | Start here: register the project, declare what the agent can do for LeanQA, see what is missing. |
| `set_project_context(project_id, base_url?, start_command?, account_identifier?, account_password?, notes?, capabilities?, user_confirmed?)` | Give what `connect` listed as missing; remembered for every run. A `start_command` that is not an ordinary dev-server command is kept only with `user_confirmed=true`. |
| `test_website(url, goal?, scenarios?, project_path?, wait_seconds?, approve_side_effects?, signin?, settings?, unattended?, paths?, checks?, skip_checks?, selector?, follow_links?, secrets?, changed_files?, only_changed?, include_json?, save_scenarios?)` | Test a running app and return a short report. The main tool. With `paths` / `checks` / `selector`, only that part is tested (see “Testing one part” below). |
| `validate_scenarios(scenarios?)` | Check scenarios (YAML, step names, values) without opening a browser. |
| `get_run_summary(run_id)` | A finished run as JSON: verdicts for scenarios and audit, failed scenarios, new findings on the changed pages and elsewhere. |
| `wait_run(run_id, wait_seconds?)` | Wait for a run without spending tokens: returns when it finishes or needs input. |
| `get_run(run_id, wait_seconds?)` | Status and report of a run; with `wait_seconds` it waits like `wait_run`. |
| `list_issues(run_id, severity?, kind?, limit?, new_only?, group?, min_severity?, format?, third_party?, origin?)` | Issues of a run, worst first, one line per rule (with its pages) by default. `new_only`: only issues not in the baseline. `format='json'`: the machine-readable list (`id, severity, rule, url, selector, role, evidence` per issue), the same as `GET /api/runs/{run_id}/issues`. |
| `get_issue(issue_id?, id?, run_id?)` | Full detail of one issue, including the screenshot's URL and file path. |
| `answer_request(request_id, answer?, decline?)` | Answer a `REQUEST #id` a paused run sent the agent, or decline it. |
| `answer_requests(answers)` | Answer several requests in one call. |
| `answer_question(question_id, answer)` | Older name of `answer_request`. |
| `answer_permission(permission_id?, allow?, remember?, request_id?)` | Relay the user's decision on a permission request. |
| `answer_signin(request_id, identifier?, password?, code?, extra?, skip?, remember?)` | Give the sign-in details the user supplied. |
| `cancel_run(run_id)` | Stop a run (only when the user asks). |
| `pause_run(run_id)` / `resume_run(run_id, secrets?)` | Hold or continue a run (only when the user asks). `resume_run` also finishes an interrupted run; pass the same `secrets` again. |
| `get_scenario_format()` | The scenario YAML format (call once, then write scenarios yourself). |
| `analyze_project(path)` | Read a project folder (stack, start command, routes, tests) and register it. |
| `list_projects()` | Projects known to LeanQA and their last result. |
| `delete_project(project_id)` | Delete a project with its runs, issues and scenarios (only when the user asks), for a project left on an old or wrong address. Its folder is not touched. |
| `list_scenarios(project_id)` | Scenarios of a project. |
| `add_scenario(project_id, scenario_yaml)` | Save a journey so it runs on every future run. |
| `run_project(project_id, scenario_ids?, wait_seconds?, approve_side_effects?, secrets?, settings?, unattended?, changed_files?, routes?, only_changed?, paths?, checks?, selector?, follow_links?)` | Run a project's saved scenarios, or only one part of it. With a `leanqa.yml` or `settings`, it starts the app, signs in per role and stops the app itself. |
| `start_load_test(project_id, kind?, users?, duration_s?, paths?, targets?, stages?, thresholds?, rps?, role?, profile?, user_confirmed?, secrets?, think_ms?, rounds?, browser_probe?, wait_seconds?)` | Start a load, stress, spike, soak or burst test as a run. |
| `get_load_stats(run_id)` | Live numbers of a load test (visitors, requests/s, p50/p95/p99, failures, 429s, stage), or its result per stage, each with its status codes (`answers: 200×1840, 409×35`). |
| `adjust_load(run_id, users?, rps?, extend_s?, next_stage?)` | Change a running load test. |
| `get_load_test_format()` | Each kind of load test, its defaults, thresholds and safety rules. |
| `get_project_file_format(project_path?, base_url?)` | The `leanqa.yml` format; with a path, a file suggested from that project's code. |
| `answer_run_setup(run_id, start_app?, submit_forms?, signin?)` | Answer every decision of a run in one call, before the browser opens. |
| `accept_baseline(run_id, issue_ids?)` | Accept a run's issues as known: later reports show only new ones. |
| `list_untested(run_id, reason?)` | Routes that were not tested, each with its reason. |
| `get_guide(topic?)` | How to use LeanQA, by topic, with real replies: `quickstart`, `flow`, `requests`, `checks`, `scenarios`, `load`, `errors`, `report-fields`, `recipes`, `inspect`. Without a topic it lists them. The same texts are the resources `leanqa://guide/<topic>` and `GET /llms/<topic>.md`; the prompts `test_my_site`, `verify_fix`, `speed_review` and `triage_failures` name the calls for common jobs. |
| `inspect_page(url, parts?, wait_seconds?, signin?, secrets?)` | One read-only look at one address with what a browser's developer tools show: title and structure, speed numbers, every request (`network.har`), console messages, cookie and storage names (never values), and files with the markup, the visible text, the accessibility outline and a screenshot. It clicks and submits nothing. A page whose script throws is inspected all the same. |
| `get_artifact(run_id, name?, query?, offset?, limit?, ocr?)` | A file a run saved, read through the server (so it also works when LeanQA runs in a container). Without `name`: the list. A screenshot comes back as an image; a text file in parts, by lines (`.jsonl`, `.txt`, `.yml`) or characters (`.html`, `.json`, `.har`), with `query` to search it. `ocr=true` on an image returns the text read in it (local OCR, then a vision model) instead of the picture. Only files in the run's own folder can be named. |
| `get_capabilities()` | Every kind of check, how to test one part, the settings, and what LeanQA does not test. |
| `get_coverage(run_id, only_gaps?)` | Per page: how it was opened, which checks ran, which did not and why; API endpoints called and documented ones never called. For WordPress: REST routes left out as public (by code, or called by the visitor page) and `register_rest_route` calls LeanQA could not read. |
| `get_user_actions(run_id)` | Everything a person did during the run, with where the run was and the effect. |
| `get_settings(project_id)` | Every project setting with its value and where it comes from (project, global, default). |
| `update_project_settings(project_id, changes, user_confirmed?)` | Change settings of one project only. `allow_destructive` needs `user_confirmed=true`, and so does a project-file block that turns on or gives a shell command (`commands.allow`, `app.start`, a role's `cookie_command`, a shared-site lock command). |
| `get_ai_status()` | Models configured (cheapest first), and what having none means for the agent's tokens. |
| `set_failure_cause(run_id, scenario, cause, note?, step?)` | Move a failed scenario to `app`, `scenario`, `tool` or `environment` after checking it; the run's status follows. |
| `doctor(project_path?)` | Why an agent does or does not see LeanQA: the server on the port, `/mcp`, every agent config naming it, the CLI agent's approval; each fault with its fix. |
| `find_app_url(project_id)` | Ask the configured model where the app runs and store the answer. |
| `suggest_scenarios(project_id, goal?)` | Ask the configured model for journey scenarios and save them. |
| `update_scenario(scenario_id, scenario_yaml?, enabled?)` / `delete_scenario(scenario_id)` | Change, turn off or delete a saved scenario. |
| `clear_baseline(project_id)` | Forget accepted issues and visual baselines (only when the user asks). |
| `export_report(run_id, format?)` | Write the full report as `json`, `xml` (JUnit) or `html`; returns the file path. |

`test_website` parameters:

- `url`: where the app runs, for example `http://localhost:3000`. A deeper path starts the crawl there, and
  that page is the one the run opens first: the pre-flight and the sign-in check look at it instead of the
  site's front page, also after sign-in was skipped or declined. If no scenario ever opens it, the run ends
  `incomplete` (see "Report lines and summary fields" below). This does not apply when only your own scenarios run.
- `goal`: plain words: "everything", "forms and validation", "accessibility on mobile", "broken
  links". Empty means the full check. Recognised goals cost no AI. With `scenarios`, the goal adds
  nothing: only the given scenarios run (the report says so in its `PLAN:` line). A goal that rules something
  out is honoured: "skip sign-in" or "public pages only" mean `signin="skip"`; "do not submit or fuzz forms" or
  "read-only" plan no forms check. A negated phrase is read as what it rules out ("Do NOT submit any form" does
  not plan the forms check).
- `scenarios`: journeys as YAML text, one object `{name, steps}`, or a list of objects or of YAML
  strings (format: `get_scenario_format`; check them first with `validate_scenarios`). Writing them
  yourself is exact and free; a journey given only in words needs a text model.
- `settings`: for this run only. Takes the `leanqa.yml` keys and the project settings
  (`{"headless": true}`, `{"step_timeout_ms": 15000}`); only `allow_destructive` is refused, since it
  needs the user's consent through `update_project_settings`.
- `changed_files` (with `project_path`): the files your change touched. Their pages are tested first,
  and new issues are split into those on those pages and the rest (the shared layout).
- `save_scenarios`: `true` stores the given scenarios in the project, so `run_project` and later runs have
  them. By default they run once and are not kept; the report's last line says which.
- `include_json`: also return the result as one `JSON:` line, the same as `get_run_summary`. It holds
  `resolved_plan` (the scenarios, which ones LeanQA added, the paths, checks and pages opened). "Scenarios:
  x/y" counts only your scenarios; any LeanQA added (a scope's crawl, changed pages) are counted apart.
- `project_path`: absolute path of the source folder, so LeanQA can use the routes and existing tests
  and start the app if it is not running.
- `wait_seconds` (default 45, max `LEANQA_AGENT_WAIT_MAX_S`, 300): how long to wait before returning. If
  the run is still going, the report's `NEXT` line says how long to `wait_run`.
- `approve_side_effects`: `true` only if the user agreed that LeanQA may submit test data into forms
  and start the app. Otherwise the run asks before it starts the app, and before a forms check, which is
  planned only when the caller names it (`checks` with `forms`, or "forms" in the goal). The plan note says
  so. A `forms.submit` declaration in `leanqa.yml` counts as approval. Without approval, buttons that change
  data are not clicked either (see "Report lines and summary fields" below).
- `signin`: `"skip"` never signs in and never asks for an account; pages behind sign-in are reported as not
  tested. `"ask"` asks when a page needs an account, whatever the goal says. Empty (the default) follows the
  goal. CLI: `leanqa run --signin skip|ask`.
- `skip_checks`: a list of check names to leave out, with the same names as `checks` (for example
  `["forms", "clicks"]`). It is applied after `checks`, the defaults and what the goal adds. Without `paths`
  or `checks` it removes the matching packs from the plan. An unknown name is reported, not ignored. CLI:
  `leanqa run --skip-check NAME` (repeatable).

The report's first line has two verdicts behind one status: `FAILED (audit: 2 blocking issues
(critical/high); scenarios passed)` says the journeys passed and the audit found blocking issues.

When `connect` is given a URL that already answers, LeanQA keeps no start command guessed from the
folder: it does not start or stop that app. A new checkout of a repository that already has a
baseline (another git worktree or clone) uses that baseline until it accepts its own. The HTTP
endpoint is stateless: it issues no `Mcp-Session-Id` and needs none.

### Report lines and summary fields

The report and the run summary (`get_run_summary`, or `include_json`) carry these, next to the fields above:

- **Waiting time.** Time spent waiting for a sign-in answer, a permission answer, the coding agent or a pause is
  shown apart from testing time. The progress line reads `… testing, … waiting` (and `(waiting for sign-in)` while
  it waits), the final report says `(of which … waiting for an answer)`, and the summary has `active_ms` and
  `waited_ms`; `duration_ms` stays the wall-clock total.
- **Requested pages.** `requested_not_opened` (`path`, `why`) lists a page named by `url` that no scenario opened.
  The run ends `incomplete`, and the report has a line starting `NOT OPENED:`. This does not apply when only your
  own scenarios run.
- **Requested pages behind sign-in.** `requested_not_tested` lists the pages given in `paths` that only showed the
  sign-in page (`path`, `why`). The run ends `incomplete`, and the report has a line starting `NOT TESTED:`. Run
  them as a signed-in role.
- **Writes held back.** Without approval, the click exploration does not click buttons whose label says they
  change data in one click (Mark done, Dismiss, Approve, Reject, Send, Review, Save, Publish, Archive, Assign,
  Move, Confirm, Apply, Submit and similar). A POST, PUT, PATCH or DELETE that one of its own clicks starts is held
  back in the browser. Sign-ins, analytics beacons and writes the page sends by themselves while loading pass.
  Steps of a scenario the caller wrote run as written; in a scenario a model wrote, a click on such a button is
  skipped. The summary has `writes.left_alone` (buttons set aside) and `writes.blocked` (method, path, control),
  the report has a line starting `WRITES HELD BACK:`, and a notice `writes-not-approved` names the labels.
- **Unverified expectations.** A check a model wrote in a journey LeanQA planned from a goal, which fails without
  having held before (earlier in the run or in an earlier run of the project), is an unverified expectation, not
  an app defect. The issue is titled `Unverified expectation in scenario "…" (step N)` with
  `details.unverified = true` and cause `scenario`; the summary has `unverified_expectations` (a count) and the report has a line
  starting `UNVERIFIED:`. A check that held before and fails now says `(this expectation held before: …)` and is
  the app's.
- **Timings.** A timing issue (largest contentful paint, layout shift, server response time, a slow API call) is
  filed only after it was measured again: the median decides, and the issue lists its samples (`details.samples`).
  A non-GET call is never sent again and is marked "measured once". Page weight is filed from one measurement.
- **Host load.** Every run records the machine's load in `summary.host` (`load_start`, `load_max`, `load_end`,
  `cpus`, `busy`). When the load per CPU is above 1.5, timing issues are filed as `info`, a notice `busy-host`
  says so, and the report has a line starting `HOST:`. On systems without a load average (Windows)
  `summary.host` is absent.

## Recommended workflow for an agent

When the user says "connect to LeanQA":

1. Call `connect(project_path, url, capabilities, context)` and fill what it lists as missing with
   `set_project_context`.
2. Call `test_website(url, goal)`; for a specific journey, call `get_scenario_format` once and pass
   `scenarios`.
3. Every report has a `STATE` and a `NEXT` line, and a `PROGRESS` line while the run is going. While `STATE: running`, call the `wait_run`
   that `NEXT` gives (or run `leanqa wait RUN_ID` in a background shell): waiting costs no tokens.
4. `STATE: needs_agent`: answer each `REQUEST #id` with `answer_request`, or decline it.
   `STATE: needs_user`: ask the user and relay the answer.
5. `STATE: done`: read details with `get_issue(issue_id)` only for the issues you will fix, fix the code,
   then run again to verify.

The full protocol (states, progress, request kinds, rules, exit codes): [protocol.md](protocol.md).
The same guide is served to agents in the MCP server instructions and at `/llms.txt`.

## Runs that need nobody

Commit a [`leanqa.yml`](project-file.md) (or pass the same keys as `settings`) with `unattended: true`:

1. `get_project_file_format(project_path)` once; write the file it suggests, and set the environment
   variables its roles name (test accounts are never written in the file).
2. `run_project(project_id, unattended=true)`: LeanQA starts the app on a throwaway database, tests
   signed out and then as each role, keeps the browser from reaching other hosts, stops the app and
   returns. It never stops in `needs_user` or `needs_agent`; whatever the file does not declare gets the
   safe answer and is listed once as a note.
3. `accept_baseline(run_id)` after the first run. Later reports list only new issues (grouped by rule),
   with counts of fixed and still-open ones.
4. After editing code, pass `changed_files` to test the routes those files serve first.

A failed start ends the run with the command, its exit code and the last lines of its output.

## Requests and permissions

A run can pause in three states; every report shows them:

- `STATE: needs_agent` (`waiting_agent`): LeanQA needs something it could not find by itself: a text
  answer no model gave, a test account, a one-time code from the database, or the result of an
  `ask_agent` step. The report shows `REQUEST #id [kind]` with the expected answer format; answer with
  `answer_request` or decline. Only kinds the agent declared in `connect` are sent. At most 8 per run;
  without an answer the run continues after 300 seconds.
- `STATE: needs_user` (`waiting_permission`): LeanQA wants to start the app with a shell command, submit
  test data into forms, or let the agent run a seeder or a command. The report shows `PERMISSION #id ...
  needs the user's consent`. The agent should ask the user and relay the decision with
  `answer_permission`; the user can also answer in the panel. Unanswered requests are denied after 15
  minutes. A declined permission is asked once and announced once per run: the same question gets the same
  answer for the rest of the run.
- `STATE: needs_user` (`waiting_signin`): a sign-in screen asks for details nobody gave. Answer with
  `answer_signin` if you know a working account (seeders, the development database), otherwise ask the
  user. When the account you gave in a `test_account` request was refused, the `SIGNIN` line says so
  and quotes the app's error. `answer_request` takes a `SIGNIN #id` too (JSON `{identifier, password,
  code}`), and `answer_signin` takes a `test_account` request id: the two are interchangeable. In a run
  you started, an account that lets LeanQA in is kept for the project, so the next run does not ask.

Projects are bound by folder first: `connect(project_path=..., url=...)` finds the project registered
for that folder. A URL registered for another folder (another checkout served on the same port
earlier) does not bind to it: the folder gets a project of its own, and the answer says so. Runs then
report the build (commit and branch) of the folder you named.

`get_run_summary` lists failed scenarios by cause: `app_defects` (the app did not do what the scenario
checks), `scenario_problems` (the scenario cannot run as written: a target that is not on the page,
a fill on something that is not a field, sign-in steps while already signed in) and
`environment_problems` (the address did not answer fully twice: a tunnel's or proxy's error page, a load
that timed out; run again). Each failure has `cause` (`app | scenario | tool | environment | unclear`) and, when there is one, `element`: the element's box and its
display, visibility and opacity, and what hides it. Scenario problems are reported at medium severity.

The harness's mistakes are kept apart from the app's: `harness_problems` lists the failures whose cause is
`scenario`, `tool` or `environment`, `failure_split` counts them, and the text report starts its failures with
`FAILURES: App defects N · Harness problems M (scenario a, tool b, environment c)`. A request that could not be
sent, or that the app rate-limited (429) where the scenario did not expect it, is an environment problem. A run
whose only failures are the harness's is `incomplete`, not `failed` (`summary.harness_only`; `leanqa run` exits
2), and JUnit marks those scenarios skipped with the reason. When you find that a failure was your scenario's
assumption (or that a "scenario problem" is a real defect), move it with `set_failure_cause(run_id, scenario,
cause, note)`: the report counts it there, marked "reclassified", and the run's status follows.

## Without MCP: plain HTTP

Agents (or scripts) without MCP can use two endpoints that answer in plain text:

```sh
curl -s -X POST http://localhost:7878/api/agent/test \
  -H 'Content-Type: application/json' \
  -d '{"url": "http://127.0.0.1:8765", "goal": "broken links"}'
```

```text
Run 4a6b7371a914: FAILED in 8s. Scenarios: 2/2 passed. Pages: 7. Issues: 6 (3 high, 3 medium). AI: 0 calls, $0.0000.
Panel: http://127.0.0.1:7878/runs/4a6b7371a914
Issues (6 of 6, worst first):
[high] network: Server error 500 on GET http://127.0.0.1:8765/api/items (/products) #53bedefff63d
[high] console: Uncaught JavaScript exception: Cannot read properties of undefined (reading 'join') (/products) #86629c411e89
[high] console: Uncaught JavaScript exception: undefinedFunctionCall is not defined (/products) #70ab737af9b9
[medium] link: Link is broken (404): http://127.0.0.1:8765/sale (/) #605bc33a44c6
[medium] image: Broken image: hero-missing.png (/) #5d4b4463ea10
[medium] console: Console error: Failed to initialise analytics: missing key (/) #717657e7219c
```

The body accepts the same fields as `test_website`. To wait for a run that was still going:

```sh
curl -s "http://localhost:7878/api/agent/runs/RUN_ID?wait_seconds=60"
# or block until it finishes or needs input, then read the exit code (0 passed, 1 problems, 2 input):
leanqa wait RUN_ID
```

`POST /api/agent/connect`, `POST /api/agent/projects/{id}/context` and
`POST /api/agent/requests/{id}` cover the rest of the protocol ([protocol.md](protocol.md#without-mcp)).

Everything else (issues, permissions, questions) is in the JSON API: [api.md](api.md).

## Snippet for your project's `AGENTS.md`

Paste this into the `AGENTS.md` (or the equivalent rules file) of a web project:

```markdown
## Browser testing with LeanQA

LeanQA is running at http://localhost:7878 (MCP: http://localhost:7878/mcp). Use it instead of
driving a browser yourself.

- Once per session, call `connect(project_path="<absolute path>", url="http://localhost:3000",
  capabilities=["read_code", "db_query"], context="<what the app does>")`.
- After changing anything a user can see (pages, forms, styles, client-side code), call
  `test_website(url="http://localhost:3000", goal="<what you changed, in a few words>")`.
- To check a specific journey, call `get_scenario_format` once and pass the steps as `scenarios`.
  Prefer role/label/text targets.
- Follow the `NEXT:` line of every result. While `STATE: running`, call `wait_run` as it says.
- `STATE: needs_agent`: answer each `REQUEST #id` with `answer_request`; decline when you cannot.
  Never invent data.
- Fix critical and high issues before you finish; open details with `get_issue(issue_id)`.
- Never set `approve_side_effects=true` unless the user agreed. If a run asks for permission,
  ask the user and relay the answer with `answer_permission`.
- Without MCP: `curl -s -X POST http://localhost:7878/api/agent/test -H 'Content-Type: application/json'
  -d '{"url": "http://localhost:3000", "goal": "..."}'`
```

Replace `http://localhost:3000` with your app's address.

## Testing one part

When the user asks to test a page, a feature or a component, test exactly that:

```text
test_website(url, paths=["/checkout", "/cart"], checks=["forms", "a11y", "api"], selector="#payment",
             follow_links=false)
```

- `paths`: pages to test; `/admin` also covers what is under it, `/orders/:id` one level. Nothing else is
  opened, and routes outside the paths are not reported as untested.
- `checks`: any of `a11y`, `perf`, `layout`, `images`, `links`, `seo`, `security`, `i18n`, `visual`, `network`,
  `clicks`, `forms`, `keyboard`, `slow_network`, `nav_resilience`, `not_found`, `api`, `mobile`, `tablet`;
  not run unless named: `offline`, `unused_code`, `memory`.
  Default: every page check plus `clicks`, `forms`, `keyboard` and `api`; without `approve_side_effects`,
  `forms` is left out unless named. `checks=["scenarios"]` (also
  `"none"` or `[]`) runs only the scenarios you pass, with no audit. Console errors and failed requests are
  always watched.
- `selector`: one component. Accessibility, clicks and forms stay inside it; the other page checks still
  look at the whole page and say so in the coverage (`(whole page)`).
- `follow_links`: also the pages those pages link to, inside the same paths.

The report starts with a `SCOPE:` line and ends with `SCOPE COMPLETE` or `SCOPE INCOMPLETE`;
`get_coverage(run_id)` lists every check that did not run, per page, with the reason. Do not tell the user a
part was tested when the coverage says it was not.

## What the user does is reported to you

A person can pause, resume or cancel a run (test bar or panel), close the test window, hide the bar,
allow or refuse a permission, answer a request or give sign-in details in the panel, or change settings
while it runs. Each is recorded with who did it, where the run was, and the effect on the results, and
appears under `USER ACTIONS` in the next report (`NEW` the first time). `wait_run` returns as soon as it
happens. Tell your user, and do not undo it or restart the run unless they ask. `get_user_actions(run_id)`
lists them all.
