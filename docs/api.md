# LeanQA HTTP API

Everything the web panel does goes through this API, served on the panel port (default `http://127.0.0.1:7878`).
Interactive reference: `/api/docs`. All bodies are JSON. Errors are `{"detail": "message"}` with status 400/403/404.

The server only accepts requests whose `Host` is local (or listed in `LEANQA_ALLOWED_HOSTS`) and refuses
state-changing requests from other websites, because it is able to start processes on your machine.

## Objects

**Project** `{id, name, path, base_url, start_command, settings, analysis, created_at}`
- `settings` (all optional): `audits: string[]`, `auto_audit: bool` (default true), `locale`, `timezone`,
  `setup_steps` (YAML list of steps run before every scenario, e.g. a login), `allow_destructive: bool`,
  `check_external_links: bool`, `visual_threshold: number` (default 0.03), `keep_app_running: bool`,
  `start_timeout_s: number` (default 120).
- `analysis`: `{languages: {name: fileCount}, frameworks: string[], test_frameworks: string[],
  start: [{command, port, base_url, source}], files, routes: [{path, method, file, framework}],
  tests: {e2e_files: string[], other_files: number, names: string[], scenarios: [...]},
  outline: {available, files, symbols: [{name, kind, file}]}, sitemap: [{url, title, status, forms, depth}]}`.
- In `GET /api/projects` (list) `analysis` is slimmed to `{languages, frameworks, test_frameworks, routes: number,
  pages: number}` and each project also has `last_run: {id, status, summary, created_at} | null` and `scenario_count`.
- `GET /api/projects/{id}` adds `reachable: bool` (does anything answer at `base_url` right now).

**Scenario** `{id, project_id, name, source, enabled, yaml, origin, created_at}`;
`source` is `project-test | smart | ai | agent | manual`.

**Run** `{id, project_id, status, options, summary, error, created_at, started_at, finished_at}`
- `status`: `queued | starting | running | waiting_permission | waiting_agent | waiting_signin | paused | passed | failed | incomplete | interrupted | cancelled`.
  A run ends with one of `passed | failed | incomplete | interrupted | cancelled`. A run whose only failures are harness problems is `incomplete` (`summary.harness_only`). `interrupted` (with `reason`) means it stopped
  from the inside: the server stopped, or the browser could not start; finished results are kept, and
  `POST /api/runs/{id}/resume` runs only the unfinished scenarios. Rows written as `error` by older versions are
  read as `interrupted`.
- `summary` (when finished): `{status, verdicts: {scenarios, audit, roles, blocking}, scenarios: {total, passed,
  failed}, issues: {total, by_severity, by_kind}, pages, duration_ms, ai: {calls, cached, cost_usd, tokens_in,
  tokens_out}, writes: {total, grouped, items}, build?, identities?, roles_failed?, not_reached?}`.
  `writes` lists every POST/PUT/PATCH/DELETE the run sent to the app (method, path, status, scenario, role, the
  action that sent it). `build` is the build under test (`{label, source, commit?, version?, assets?,
  same_as_previous}`). `identities[role]` says who was found signed in (`confirmed | unconfirmed | mismatch`). A run
  is `failed` when a role could not sign in as itself or no scenario ran at all; `not_reached` lists the steps per
  scenario that never ran (their status is `not_reached`).
- `options.scenarios`: names of the scenarios in the run.
- `GET /api/runs/{id}` adds `results`, `issues`, `questions` (pending), `permissions` (pending), `project: {id, name, base_url}`,
  `progress: {percent, phase, scenario, scenario_index, scenario_total, step_index, step_total, elapsed_s, eta_s}`.
- `GET /api/runs` rows add `project_name`.

**Result** `{id, run_id, scenario_id, name, source, status, duration_ms, steps, error}`;
`steps[]`: `{index, label, status, duration_ms, error, note, screenshot?}`, status `passed | healed | failed | skipped |
not_reached` (after a failed step, or every step of a scenario whose role could not sign in).

**Issue** `{id, run_id, project_id, scenario, severity, kind, title, description, url, screenshot, details,
fingerprint, rule, stable, ref, status, created_at}`. `ref` is the reference the reports show (`#ref`), stable
across runs. `rule` groups issues of the same kind (one report
line per rule); `stable` is the key the baseline compares across runs. `details.roles` lists the roles
that found it.
- `severity`: `critical | high | medium | low | info`.
- `kind`: `console | network | a11y | layout | image | link | form | security | seo | perf | i18n | visual |
  interaction | overlay | api | coverage | load | assertion | locator`.
- An `assertion` issue has `details.cause`: `app` (the app did not do what was checked), `scenario` (the
  scenario cannot run as written) or `unclear`, and `details.element` when the step names an element: its
  `box`, `viewport`, `display`, `visibility`, `opacity` and `hidden_by` (what hides it, empty when shown).
- `screenshot` is a path relative to `/artifacts/` (may be empty). Show it with `<img src="/artifacts/{screenshot}">`.
- `details.viewport` is always present; `details.occurrences` counts repeats. Visual issues have
  `details.baseline`, `details.current`, `details.diff` (artifact paths) and `details.ratio`.
- `status`: `open | ignored | fixed`.

**RunIssue** (`GET /api/runs/{id}/issues`, also `list_issues(run_id, format='json')`): `{id, row_id, severity,
rule, kind, title, url, selector, selectors, role, roles, origin, status, scenario, evidence}`. `id` is `#ref`
(stable across runs; `get_issue` takes it), `row_id` the database row; `selector` is the first affected element
(`selectors` all of them); an issue whose `origin` is not `own` has `counted: false` and `not_counted_because` (it keeps its severity but never decides the run's result); `role` the first role that found it (`""` signed out); `evidence` holds `description`,
`screenshot` (an `/artifacts/...` URL) and the detail keys that prove the finding (`html`, `resource`, `status`,
`payload`, `covered_by`...). Sorted worst first.

**Permission** `{id, project_id, run_id, kind, detail, status, remember, created_at}`;
`kind`: `run_command | submit_forms`; `status`: `pending | allowed | denied`. The list adds `project_name`.

**Question** `{id, run_id, project_id, purpose, question, status, answer, created_at}`; `status`: `pending | answered | expired`.

**Model** `{id, name, kind, base_url, api_key (masked), model, price_in, price_out, enabled, source}`;
`kind`: `text | vision | both`; prices are USD per 1M tokens; `source`: `env | panel` (env models are read-only).

## Endpoints

| Method | Path | Body | Returns |
|---|---|---|---|
| GET | `/api/health` | | `{ok, version, active_runs}` (`active_runs`: how many runs a restart would interrupt) |
| GET | `/api/meta` | | `{version, panel_url, mcp_url, actions, audits, viewports, dsl_reference, agent_guide, text_ai, vision_ai, in_docker}` |
| GET | `/api/settings` | | all settings (keys masked) |
| PUT | `/api/settings` | any of `ai_mode, ai_budget_usd, headless, extension, max_parallel, agent_help, step_timeout_ms, trace, record_video, show_bar, real_input, click_links, nav_timeout_ms, agent_max_questions, lock_input` | settings |
| GET | `/api/models` | | Model[] cheapest first |
| POST | `/api/models` | `{name, kind, base_url, api_key, model, price_in, price_out, enabled}` | Model |
| PATCH | `/api/models/{id}` | partial model (empty `api_key` keeps the stored key) | Model[] |
| DELETE | `/api/models/{id}` | | `{ok}` |
| POST | `/api/models/{id}/test` | | `{ok, reply?}` or `{ok: false, error}` |
| GET | `/api/fs?path=` | | `{path, parent, folders: [{name, path}], looks_like_project}` |
| GET | `/api/projects` | | Project[] |
| POST | `/api/projects` | `{path?, base_url?, name?, start_command?, settings?}` (path or base_url required) | Project |
| GET | `/api/projects/{id}` | | Project |
| PATCH | `/api/projects/{id}` | `{name?, base_url?, start_command?, settings?}` | Project |
| DELETE | `/api/projects/{id}` | | `{ok}` |
| POST | `/api/projects/{id}/analyze` | | Project (re-reads the folder, keeps custom scenarios) |
| GET | `/api/projects/{id}/scenarios` | | Scenario[] |
| POST | `/api/projects/{id}/scenarios` | `{yaml, enabled?}` | Scenario |
| POST | `/api/projects/{id}/scenarios/suggest` | `{goal?}` | Scenario[] (needs a text model; 400 otherwise) |
| GET | `/api/projects/{id}/export.py` | | plain text: the scenarios as a pytest + Playwright file |
| POST | `/api/scenarios/validate` | `{yaml}` | `{ok, name, steps: string[]}` or `{ok: false, error}` |
| PATCH | `/api/scenarios/{id}` | `{yaml?, enabled?}` | Scenario |
| DELETE | `/api/scenarios/{id}` | | `{ok}` |
| POST | `/api/projects/{id}/runs` | `{scenario_ids?, ai_mode?, headless?, auto_approve?}` | Run |
| POST | `/api/projects/{id}/load` | `{kind?, users?, duration_s?, paths?, user_confirmed?}`: `kind` is `smoke` (default) `\| load \| stress \| spike \| soak \| burst`; `users` and `duration_s` empty: the kind's defaults; `paths`: pages to request (GET), empty: the app's public pages; `user_confirmed`: the person agreed to load a host that is not this machine or a private network, or to writes. An unknown field or kind is refused with 422 | Run (`options.kind` is `load`; watch it with `GET /api/runs/{id}/load`). What the load rules refuse (a host that is not local without `user_confirmed`, a bad setting, a target that is not allowed) answers 400 with the reason in `detail`; an unknown project 404 |
| GET | `/api/load/defaults` | | `{kinds: [{kind, help, users, duration_s}], max_users, max_duration_s}`: each kind with one line on what it does and its default visitors and duration (`duration_s` 0 for `burst`), and the server's hard limits (`LEANQA_LOAD_MAX_USERS`, `LEANQA_LOAD_MAX_DURATION_S`) |
| GET | `/api/runs?project_id=&limit=` | | Run[] newest first |
| GET | `/api/runs/{id}` | | Run with results and issues |
| GET | `/api/runs/{id}/events` | | Event[] (history, for reconnecting) |
| POST | `/api/runs/{id}/cancel` | `{by?}` (`bar`, `panel`, `agent`) | `{ok}` |
| POST | `/api/runs/{id}/pause` | `{by?, reason?}` | `{ok, pause}`: the run holds at its next checkpoint (status `paused`) |
| POST | `/api/runs/{id}/resume` | `{by?}` | `{ok}` |
| POST | `/api/runs/{id}/hide-bar` | `{by?}` | `{ok}`: the person hid the test bar; turns `show_bar` off and is reported to the agent |
| DELETE | `/api/runs/{id}` | | `{ok}` |
| GET | `/api/runs/{id}/report.html` \| `.xml` \| `.json` | | file |
| GET | `/api/runs/{id}/issues` | `?min_severity=&role=&origin=` | `{run_id, status, count, by_origin, issues: [RunIssue]}`: the project's own issues first, then the site's, then third parties' (404 for an unknown run) |
| POST | `/api/runs/{id}/baseline` | `{issue_ids?}` | `{accepted}` (later runs report only new issues) |
| POST | `/api/runs/{id}/setup` | `{start_app?, submit_forms?, signin?}` | answers the run's `run_setup` permission |
| GET | `/api/issues?project_id=&run_id=&severity=&kind=&status=&origin=&limit=` | | Issue[] (without `run_id`: each project's latest finished run; `origin`: own, third_party or site; `limit` up to 2000, default 500, applied after the origin filter) |
| PATCH | `/api/issues/{id}` | `{status: open\|ignored\|fixed}` | Issue |
| POST | `/api/issues/{id}/accept-baseline` | | `{ok}` (visual issues: accept the new look) |
| GET | `/api/permissions?status=pending` | | Permission[] |
| POST | `/api/permissions/{id}` | `{allow, remember}` | Permission |
| DELETE | `/api/permissions/{id}` | | `{ok}` (forget a remembered decision) |
| GET | `/api/questions?status=pending` | | Question[] |
| POST | `/api/questions/{id}` | `{answer}` | Question |
| GET | `/api/analytics?project_id=` | | see below |
| POST | `/api/agent/test` | `{url, goal?, scenarios?, project_path?, wait_seconds?, approve_side_effects?, settings?, unattended?, paths?, checks?, selector?, follow_links?, secrets?, changed_files?, only_changed?}` (as `test_website`; an unknown field is refused with 422) | plain text report |
| GET | `/api/agent/runs/{id}?wait_seconds=` | | plain text report |
| POST | `/api/agent/connect` | `{project_path?, url?, capabilities?, context?, agent_name?}` | plain text |
| POST | `/api/agent/projects/{id}/context` | `{base_url?, start_command?, account_identifier?, account_password?, notes?, capabilities?}` | plain text |
| POST | `/api/agent/requests/{id}` | `{answer?, decline?}` | plain text |
| GET | `/api/runs/{id}/progress` | | `{status, state, percent, eta_s, ...}` |
| GET | `/llms.txt` | | plain text guide for agents |
| POST | `/mcp` | MCP streamable HTTP | |
| GET | `/artifacts/{path}` | | screenshot / trace file |

**Analytics** `{runs: {total, passed, failed, pass_rate}, trend: [{run_id, at, status, issues, by_severity,
duration_ms, ai_cost_usd}] (oldest first), open_issues: {total, by_severity, by_kind, worst_pages: [[path, count]]},
flaky: [{name, runs, failed}], ai: {by_model: [{tier, model, calls, cached, cost, tokens_in, tokens_out}],
total_cost_usd, calls, cached}}`. `tier` is `text | vision | agent`.

## Live events: `WS /ws`

One JSON object per message, for all runs. Every event has `type`, `run_id` and `ts`. A connection whose `Host`
or `Origin` is not local is refused before it is accepted (close code 1008).

| type | fields |
|---|---|
| `run.status` | `project_id, status, summary?, error?` |
| `run.progress` | the run's progress snapshot (`percent, phase, scenario, scenario_index`, time left), sent at most once a second while the run moves on |
| `run.paused` | `project_id, pause`: the run was paused |
| `run.resumed` | `project_id`: the paused run carries on |
| `log` | `level (info\|warning\|error), message` |
| `notice` | `notice`: something LeanQA was unsure of or had to give up on (once per code, with a count) |
| `user_action` | `action`: an action taken on the run, with its effect (kept in the run summary too) |
| `load` | `live`: the current numbers of a load test, at most once a second (not stored) |
| `signin.request` | `project_id, request`: the run waits for a sign-in detail (account, verification code) |
| `signin.answered` | `request_id`: the run no longer waits for that sign-in request |
| `scenario.start` | `name, index, total, source, steps: string[]` |
| `step` | `scenario, index, total, label, status (running\|passed\|healed\|failed\|skipped), duration_ms, error, note, screenshot?` |
| `scenario.end` | `name, status, index, total, duration_ms, error, trace` |
| `issue` | `issue: Issue` |
| `page` | `url, index, queued` (crawl progress) |
| `screen` | `action: "attach"` (a new page is being tested) |
| `artifact` | `kind, path, name` |
| `permission.request` | `project_id, permission: Permission` |
| `permission.answered` | `permission_id, allowed` |
| `question` | `project_id, question: Question` |
| `question.answered` | `question_id, status (answered\|expired)` |

## Live browser view: `WS /ws/runs/{run_id}/screen`

Binary messages, each one a JPEG frame of the page under test (max 1280x900). Frames arrive only when the
picture changes. The socket closes when the run ends. Works headless and inside Docker. A connection whose `Host`
or `Origin` is not local is refused, as for `/ws`.

## Messages from the engine to the browser extension

The page under test receives `window.postMessage({source: "leanqa", type: "hud", run, api, project, scenario,
step, index, total, status, percent, phase, scenario_index, scenario_total, eta_s, paused, hidden, locked})` before and after
every step, on every page a crawl opens, and when the run pauses, resumes or ends (`status`: `running | passed |
healed | failed | skipped | waiting | paused | finished`). The companion extension draws the testing bar from it;
`hidden` is `true` when the `show_bar` setting is off; `locked` is `true` while the window is watch-only (setting
`lock_input`), when the browser drops the person's clicks, the bar's included, so the bar points to the panel. The bar's buttons call `pause`, `resume` and `cancel` above
with `{by: "bar"}`, and Hide calls `POST /api/runs/{id}/hide-bar` (which sets `show_bar` to `false`), only on
`127.0.0.1` / `localhost`.
