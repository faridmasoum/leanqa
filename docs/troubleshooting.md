# Troubleshooting

Start with `leanqa doctor`: it checks Python, the browser, the data folder, the port, the extension
and the configured models, and prints a fix for each problem.

## "Chromium browser is installed" fails / "Executable doesn't exist"

LeanQA drives the Chromium build that matches its Playwright version. Download it with:

```sh
leanqa install-browser
```

On **Linux**, Chromium also needs system libraries. If the browser downloads but does not start,
install them with Playwright's helper, using the Python that LeanQA is installed in. For an
installation made by `install.sh` that is typically:

```sh
sudo ~/.local/share/uv/tools/leanqa/bin/python -m playwright install-deps chromium
```

(From a source checkout: `sudo .venv/bin/python -m playwright install-deps chromium`.) Or use Docker,
which has everything included.

## Port 7878 is already in use

Another program (or another LeanQA) is using the port. `leanqa doctor` reports it. Either stop the
other program or pick another port:

```sh
leanqa up --port 7900          # or: LEANQA_PORT=7900 leanqa up
```

Remember to change the MCP URL in your agent's configuration to the new port. On macOS and Linux,
`lsof -iTCP:7878 -sTCP:LISTEN` shows what is using the port.

## The folder picker cannot open a folder (macOS)

The panel shows "no permission to read ...". macOS protects Desktop, Documents, Downloads and some
other folders. Give the terminal app you started LeanQA from access in
**System Settings > Privacy & Security > Files and Folders** (or **Full Disk Access**), then restart
LeanQA from that terminal. You can also type the path of a project folder directly.

## "nothing answers at http://localhost:3000"

LeanQA tests a running app. Either:

- start your app yourself and run again, or
- give the project its folder and a start command (detected automatically for common stacks, editable
  on the project page). LeanQA then asks permission to start it, waits up to `start_timeout_s`
  (default 120 seconds) for the URL to answer, and stops it after the run (unless
  `keep_app_running` is on).

Other causes: the URL or port is wrong (open it in your browser to check), the app listens only on a
different interface, or you are running LeanQA in Docker and used `localhost` (use
`host.docker.internal`, see [docker.md](docker.md)).

"`npm run dev` exited with code 1 before the app came up" shows the last lines of the app's output:
the problem is in starting the app (missing dependencies, wrong folder, port taken).

## "... is Vite's asset server, not the application" / "another server owns this port"

Something answers at the project's URL, but it is not the project: Vite's placeholder page for a
Laravel app, a 404 on `/` although the code serves `/`, or a container from another compose project.
LeanQA stops instead of reporting dozens of false "page could not be opened" issues. Fix it by:

- pressing **Re-analyse** on the project page (the URL follows the code unless you set it yourself),
- pressing **Ask AI** (needs a text model) to let a model read a short, secret-free summary of the
  compose file, `.env` keys, scripts and README and suggest the URL and start command, or
- editing **Base URL** yourself. A URL you set is never replaced by re-analysis.

Paths LeanQA reads from the code (routes) are only candidates while crawling: one that does not open
is logged and skipped, never reported as an issue.

## A run seems stuck ("waiting_permission" or "waiting_agent")

- **waiting_permission**: LeanQA wants to start your app or submit test data into forms, and is waiting
  for your answer. Answer in the panel (a prompt appears on every page): *Allow once*, *Always allow
  for this project* or *Deny*. Unanswered requests are denied after 15 minutes. To pre-approve: `leanqa
  run --yes`, `"auto_approve": true` in `POST /api/projects/{id}/runs`, or `approve_side_effects: true` from an agent
  (only with the user's consent). Remembered decisions are listed in Settings, where they can be
  removed.
- **waiting_agent**: the run asked the coding agent that started it a question. The agent answers with
  `answer_question`; otherwise the run continues by itself after 300 seconds (`agent_help_timeout_s`). Turn this off with
  `LEANQA_AGENT_HELP=false`.

## The companion extension does not appear

- The extension is loaded only into the Chromium that LeanQA starts. Branded Google Chrome no longer
  lets programs side-load extensions from the command line, which is why LeanQA uses Playwright's
  bundled Chromium.
- With `LEANQA_CDP_URL` (attach to your own Chrome) the extension is not loaded. Install it by hand if
  you want the recorder there: `chrome://extensions` > Developer mode > *Load unpacked* > the
  `extension` folder inside the installed `leanqa` package (`src/leanqa/extension` in the repository).
- `LEANQA_EXTENSION=false` (or the panel setting) turns it off.
- Tests run the same with or without it.

## Model errors

AI is optional and a failing model never fails a test run: LeanQA moves on to the next model, or
continues without one. To find out why a model is not used:

- `leanqa doctor` shows which text and vision models come from the environment. A vision model needs
  `LEANQA_VISION_API_KEY` (unless its endpoint is local).
- In the panel, Settings > Models > *Test* sends a one-word prompt and shows the provider's error
  (wrong key, wrong model name, wrong base URL).
- The base URL must be the OpenAI-compatible root, without `/chat/completions` (LeanQA adds it).
- `LEANQA_AI_MODE=off` disables all models, and once the run's budget (`LEANQA_AI_BUDGET_USD`) is used
  up, paid models are skipped for the rest of the run.
- A journey given in words ("log in and buy something") is not tested without a text model; LeanQA says
  so. Write it as a scenario instead ([scenarios.md](scenarios.md)).

## "host 'x' is not allowed; set LEANQA_ALLOWED_HOSTS" (HTTP 403)

The server accepts only requests addressed to `localhost`, `127.0.0.1`, `::1` or
`host.docker.internal`, to protect against DNS-rebinding attacks. If you reach it by another name,
add the name to `LEANQA_ALLOWED_HOSTS` (environment variable or `.env`).
"cross-site requests are not accepted" means another website tried to send a state-changing request
to LeanQA; this is refused on purpose.

## Docker: the app on my computer is not reachable (Linux)

Use `http://host.docker.internal:PORT`, keep the `extra_hosts` line of `docker-compose.yml`, and make
the app listen on `0.0.0.0` rather than `127.0.0.1`. Details: [docker.md](docker.md).

## A run is "interrupted"

The LeanQA server stopped while the run was active (closed, killed, restarted), or the browser could not be started
(tried twice). The finished scenarios are kept and the report lists the remaining ones; `resume_run(run_id)` (MCP),
`POST /api/runs/{id}/resume` or the Resume button in the panel runs only those, in the same run. The server writes
each start and stop to `server.log` in LeanQA's data folder, including a line when the previous server was killed
or crashed.

## "LeanQA is already running for this data folder"

Only one server runs per data folder, because two servers on one database would both write to the same runs. A
second `leanqa up` names the process that holds it (pid, port, start time) and exits. Stop that one, or give the
second server its own `LEANQA_HOME`. "Port N is already in use" means another program listens there: `lsof -i :N`
names it.

## "Signing in looked successful, but the app still treats the browser as signed out"

After signing in, LeanQA opens an address that asked to sign in before. If it shows the sign-in screen again, the
sign-in did not really work, so LeanQA stops (it does not ask for the details again and does not loop) and reports
the pages behind sign-in as not tested. Check the details in the project's settings; for a one-time code, enter a
fixed test code; or write explicit sign-in steps (Settings → Sign in → Advanced), which also cover extra steps such
as accepting terms.

Some pages lead to the sign-in screen even with a live session: steps of the sign-up flow that need data from the
previous step (an invite-code page opened directly, for example). Before calling a session lost, LeanQA opens a page
that worked after signing in; if it still opens, the page is logged as a step of the sign-in flow and the run goes on
signed in.

## "The signed-in account cannot use /admin" (or another section)

API calls from the rest of the site work with the session, but one section of the site (the first part of its
address, such as `/admin` or `/supporter`) only gets HTTP 401 or 403. That is usually a separate panel with its own
sign-in or role, not a broken session, so it is reported as information. To test that section, run a project whose
sign-in details belong to an account of that panel.

## "The app is rate-limiting the test (HTTP 429)"

A sign-in attempt that gets HTTP 429 is not counted as wrong details: LeanQA waits for the time the app asks
(at most a minute) and sends the same details again, up to three times. Set the project's pace to *gentle*, or raise the rate limit of the test environment. LeanQA already slows down by
itself, but pages tested while throttled may lack data.

## The run passed but there are issues / the run failed but every scenario passed

A run fails when a scenario fails **or** when a critical or high issue is found. Medium, low and info
issues are reported but do not fail the run. See [checks.md](checks.md).

## Too many or wrong findings

Heuristic checks (blurry images, form validation, focus indicators, soft 404) can be wrong; they are
labelled low severity. Mark an issue as *ignored* in the panel, limit the audits in the project
settings, or remove a smart scenario you do not need. Visual regression differences that are intended
are accepted as the new baseline from the issue.
