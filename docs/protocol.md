# The agent protocol

This is how a coding agent and LeanQA work together. LeanQA does the testing itself, in plain Python,
and spends no tokens doing it. The agent is the last rung: LeanQA hands it only what it cannot find
on its own, such as a test account, a code stored in the database, or where the app runs. Waiting for a
run costs the agent nothing.

Protocol version: **1**. It is served at `/api/meta` (`agent_protocol`), in the MCP server
instructions and at `/llms.txt`. The code that defines it is in `src/leanqa/mcp/protocol.py`.

## The flow

```text
agent                                   LeanQA
  │ connect(project_path, url,            │ finds or registers the project, reads the folder,
  │         capabilities, context) ──────▶│ records what the agent can do
  │◀──── what it found + what is missing  │
  │ set_project_context(...) ────────────▶│ (only for what was missing; remembered)
  │ test_website(url, goal) ─────────────▶│ starts a run
  │◀──── STATE: running / PROGRESS / NEXT │
  │ wait_run(run_id, wait_seconds) ──────▶│ holds the call open; no tokens spent
  │                                       │ ... tests in the browser ...
  │                                       │ needs a test account: parks the run
  │◀──── STATE: needs_agent, REQUEST #id  │
  │ answer_request(id, answer) ──────────▶│ the run continues
  │ wait_run(run_id, wait_seconds) ──────▶│
  │◀──── STATE: done, issues, NEXT        │
```

## Step 1: connect

`connect(project_path?, url?, capabilities?, context?, agent_name?)`

- `project_path`: absolute path of the source folder. LeanQA reads routes, seeders, existing tests and
  how to start the app from it.
- `url`: where the app runs.
- `capabilities`: what the agent can do for LeanQA. LeanQA only sends requests the agent declared it can
  serve; anything else falls back to what LeanQA does alone (or to asking the user).

  | Capability | Meaning |
  |---|---|
  | `read_code` | read the project's source, config and seeders |
  | `db_query` | run read-only queries on the app's development database |
  | `run_command` | run a shell command in the project and return its output |
  | `seed` | run the project's seeders or create test data |
  | `view_images` | look at a screenshot file and answer a question about it |

- `context`: 3 to 5 lines on what the app is for and its main user journeys. It is added to the brief a
  model gets when it plans journeys.

The reply lists what LeanQA found by itself and what is missing, decided without any AI: no URL, a URL
it is unsure of, a sign-in page with no test account in the code, no description of the app. Fill those
once with `set_project_context(project_id, base_url?, start_command?, account_identifier?,
account_password?, notes?, capabilities?)`. Everything is stored with the project and reused by every
later run, so it is never asked again.

## Step 2: the three fixed lines

Every report (`test_website`, `run_project`, `wait_run`, `get_run`) carries:

```text
STATE: running | needs_agent | needs_user | paused | interrupted | done
PROGRESS: 42% (scenario 3/7 “Checkout”, step 5/12), 2 issues so far, about 80s left, 35s elapsed
NEXT: wait_run('3fa9c1', wait_seconds=90)
```

`STATE` and `NEXT` are in every report. `PROGRESS` is there while the run is going; a finished report
(`STATE: done`) leaves it out. A finished run with nothing new to fix still has a `NEXT` line, which says so.

A call that fails (an unknown id, a missing or invalid argument, a refused action, a missing consent) answers
with the sentence that says what was wrong, then two fixed lines:

```text
CODE: not_found | missing_argument | invalid_argument | invalid_scenario | invalid_settings |
      needs_user_consent | not_allowed | wrong_state | nothing_to_do | not_available
NEXT: the call or action that resolves it
```

`needs_user_consent` always means: ask the user, and repeat the call with the flag it names only on their yes.

| STATE | Run status | What the agent does |
|---|---|---|
| `running` | queued, starting, running | call what `NEXT` says (a `wait_run`) |
| `needs_agent` | waiting_agent | answer each `REQUEST #id`, then `wait_run` |
| `needs_user` | waiting_permission, waiting_signin | ask the user, relay with `answer_permission`; a `SIGNIN #id` is answered with `answer_signin` (or `answer_request` with JSON), with a working account you know or one the user gives |
| `paused` | paused | nothing: a person paused it (test bar, panel, closed window) and resumes it. Reported once, with `PAUSED BY` and where the run stopped; later `wait_run` calls hold quietly. `resume_run` / `cancel_run` only on the user's word |
| `interrupted` | interrupted | the run stopped from the inside (the server stopped or restarted, the browser did not start). `Reason:` says why, the report lists the finished and the remaining scenarios; `resume_run(run_id)` runs only the remaining ones in the same run |
| `done` | passed, failed, cancelled | read issues, fix, run again. A run a person cancelled says `CANCELLED BY` and how far it got |

A run ends with one outcome word, the same in every report, export and exit code: `passed | failed |
interrupted | cancelled`. Older runs stored as `error` are shown as `interrupted`.

`PROGRESS` is computed in Python (`src/leanqa/engine/progress.py`):

- The unit of work is a step. Smart steps weigh more (`crawl` 8, `fuzz_forms` 6, audits and flows 2),
  and a crawl reports progress page by page.
- Starting the app and signing in take the first 5%. The percentage only goes up, and reaches 100 only
  when the run is over.
- The time left comes from how long the same scenarios took in the project's runs of the last 30 days,
  scaled by how this run's finished scenarios compare with their earlier times (a slower site or machine
  makes every remaining estimate longer). Scenarios without history use the measured time of each kind
  of step in this run. Before anything can be measured it is left out rather than guessed.
- Time spent waiting for the agent or the user is not counted.

## Step 3: waiting without tokens

`wait_run(run_id, wait_seconds)` returns as soon as the run finishes, needs the agent or the user, or
`wait_seconds` pass, whichever comes first. LeanQA sleeps on the run's change signal instead of polling.
`NEXT` suggests `wait_seconds` from the time left (at least 15 seconds, at most
`LEANQA_AGENT_WAIT_MAX_S`, default 300), so a ten-minute run takes two or three calls. Clients that send
an MCP progress token also get progress notifications every few seconds during the wait.

An agent with a shell can spend nothing at all: run `leanqa wait RUN_ID` in the background. It blocks
until the run finishes or needs input, prints the report, and exits with:

| Exit code | Meaning |
|---|---|
| 0 | the run passed |
| 1 | the run found problems (or failed, or was cancelled) |
| 2 | the run waits for the agent or the user, or a person paused it: read the report |
| 3 | `--timeout` passed (default 3600 seconds) |
| 4 | the server is not reachable, or the run does not exist |
| 5 | the run was interrupted (the server stopped, the browser did not start): `resume_run` finishes it |
| 6 | the run is incomplete: no app defect was found, but some scenarios could not be judged (the report says which and why) |

Progress lines go to stderr while it waits (`--quiet` turns them off); the report goes to stdout.

## Step 4: requests from LeanQA

When a run is parked for the agent, the report shows each request:

```text
REQUEST #3d19a9e5333b [db_query] answer with answer_request('3d19a9e5333b', answer=...) as the result as
plain text: one value, or a few short lines; answer_request('3d19a9e5333b', decline=true) if you cannot:
How many users are in the database?
Context: page: http://127.0.0.1:8799/login; scenario: Explore and check
```

| Kind | Capability needed | Sent when | Expected answer |
|---|---|---|---|
| `question` | none | no model could answer (for example which button is "Checkout" after a redesign) | short text |
| `plan` | none | a journey was given in words and no text model is configured | scenarios in the LeanQA YAML format |
| `project_info` | `read_code` | an `ask_agent` step asks about the project (an unclear URL is listed by `connect` instead) | `{"base_url": "...", "start_command": "..."}` |
| `test_account` | `read_code`, `db_query` or `seed` | a sign-in screen, and no account in the code or the settings | `{"identifier": "...", "password": "..."}` |
| `db_query` | `db_query` | a one-time sign-in code, or an `ask_agent` step | the value as text |
| `seed` | `seed` | an `ask_agent` step asks for test data | what was created |
| `command` | `run_command` | an `ask_agent` step asks for a command's output | the output |
| `look` | `view_images` | a question about a screenshot (an `ask_vision` step) and no vision model is configured | the answer in the format the request names; the image path is in the request and its `screenshot` context |

With no text model configured, the `question` requests also cover what a model would decide during a run:
whether a page is a sign-in screen, what a dialog is and which button closes it safely, and which values a
form will accept. Up to 20 requests per run are sent then (8 with a model).

## What the user did

Reports carry a `USER ACTIONS` block when a person acted on the run: paused, resumed or cancelled it (test
bar or panel), closed the test window, hid the bar, allowed or refused a permission, answered a request or
gave sign-in details in the panel, or changed settings. Each line names who, where the run was, and the
effect on the results; `NEW` marks those not reported before. `wait_run` returns as soon as one happens.
The agent tells its user and never undoes them or restarts the run on its own.

Answer with `answer_request(request_id, answer)`, several at once with
`answer_requests([{"request_id": ..., "answer": ...}, ...])`, or `answer_request(request_id,
decline=true)` when the agent cannot help. A declined request is better than an invented answer: the
run carries on with what LeanQA can do alone.

Rules LeanQA follows:

- **Cheapest first.** A request is sent only after LeanQA's own methods failed: the project's code
  (seeders, fixed development codes), stored settings, the cache, then the configured models.
- **Never twice.** Answers that stay true are stored with the project. An account the agent gave is
  saved to the project's sign-in settings once it let LeanQA in.
- **Only the local app.** Sign-in requests (`test_account`, a one-time code) are only sent for an app
  on this machine (`localhost`, `127.0.0.1`, `*.test`, `*.local`, ...).
- **Consent for side effects.** `seed` and `command` requests first ask the user's permission, like
  starting the app does (`approve_side_effects=true` pre-approves).
- **Bounded.** At most `LEANQA_AGENT_MAX_QUESTIONS` (default 8) requests per run. Each waits up to
  `LEANQA_AGENT_HELP_TIMEOUT_S` (default 300 seconds), then the run carries on without the answer.
- **Checked.** An unusable answer (not JSON where JSON was asked, a code with spaces in it) is sent back
  once with the reason.

## Checks only the agent can do: the `ask_agent` step

A scenario can hand one check to the agent, typically a database query after an action:

```yaml
name: Checkout stores the order
steps:
  - goto: /products/1
  - click: {role: button, name: Add to cart}
  - click: {role: button, name: Check out}
  - expect_text: Thank you
  - ask_agent: {kind: db_query, question: "How many orders does user demo have now?", expect: "1"}
```

- `kind`: `question`, `db_query` or `command` (any request kind is accepted).
- `expect` (optional): the answer must contain it, or match `re:REGEX`. Without it, the answer is only
  recorded in the step's note.
- `remember: true`: keep the answer for later runs, for facts that do not change.

Without an agent behind the run, or without the capability, the step is skipped and the run says why.

## Without MCP

The same protocol over HTTP, with plain-text answers:

| MCP tool | HTTP |
|---|---|
| `connect` | `POST /api/agent/connect` with the same fields as JSON |
| `set_project_context` | `POST /api/agent/projects/{project_id}/context` |
| `test_website` | `POST /api/agent/test` |
| `wait_run` / `get_run` | `GET /api/agent/runs/{run_id}?wait_seconds=60` |
| `list_issues(format='json')` | `GET /api/runs/{run_id}/issues?min_severity=&role=&origin=` (JSON) |
| `answer_request` | `POST /api/agent/requests/{request_id}` with `{"answer": "..."}` or `{"decline": true}` |

`GET /api/runs/{run_id}/progress` returns the progress as JSON, with `state`.
