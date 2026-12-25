# Configuration

LeanQA works with no configuration at all. Everything below is optional.

Settings come from, in increasing priority:

1. the defaults below;
2. a `.env` file in the folder where you start LeanQA (copy [`.env.example`](../.env.example));
3. environment variables (`LEANQA_PORT=7979 leanqa up`);
4. for the settings marked **panel**, the value saved in the panel (Settings), which is stored in the
   database and wins over the environment until changed again.

Command-line options (`--port`, `--ai`, `--headed`, ...) apply to that command only.

## Environment variables

### Panel and server

| Variable | Default | Meaning |
|---|---|---|
| `LEANQA_HOST` | `127.0.0.1` | Address to listen on. Use `0.0.0.0` only inside Docker or on a network you trust: the panel has no login. |
| `LEANQA_PORT` | `7878` | Port of the panel, the API and the MCP endpoint. |
| `LEANQA_HOME` | `~/.leanqa` | Data folder (database, screenshots, baselines). |
| `LEANQA_ALLOWED_HOSTS` | (empty) | Extra host names allowed to reach the server, comma separated (for example a name you gave the machine on your LAN). `*` allows any host. |
| `LEANQA_PROJECTS_ROOT` | (none) | Restricts the panel's folder picker to this folder and refuses a project folder outside it, whether it comes from the panel, the API or an agent (set to `/projects` in Docker). |
| `LEANQA_OPEN_BROWSER` | `true` | Open the panel in your browser when `leanqa up` starts. |
| `LEANQA_NOTIFY` | `true` | Show a desktop notification (macOS, Linux, Windows) when a run waits for you: sign-in details, a permission, a question. The panel also opens the prompt by itself, puts the cursor in it, blinks its tab title and plays a short tone (switch off in the prompt). Runs a coding agent started stay quiet: their requests go to that agent, and the panel only lists them (under the bell and on the run's page), where you can still answer instead. |

### Browser

| Variable | Default | Meaning |
|---|---|---|
| `LEANQA_HEADLESS` | `false` | **panel.** `true` hides the browser window. The panel's live view works either way. `leanqa run` is headless unless you pass `--headed`. |
| `LEANQA_EXTENSION` | `true` | **panel.** Load the companion extension (testing bar + recorder) into the test browser. |
| `LEANQA_SHOW_BAR` | `true` | **panel.** The testing bar in the tested page (progress, Pause / Cancel / Hide). `false`: progress only in the panel. |
| `LEANQA_LOCK_INPUT` | `true` | **panel.** Keep the visible test window watch-only during a run: your mouse, wheel and keyboard do not reach its tab, so they cannot disturb the test (the page looks the same). Pausing the run gives the window back until it resumes; it is yours again when the run ends. While locked, the testing bar's buttons cannot be clicked either: pause or cancel in the panel. |
| `LEANQA_MAX_PARALLEL` | `2` | **panel.** How many runs may use a browser at the same time. More runs wait in the queue. |
| `LEANQA_WINDOW_IDLE_S` | `300` | A project's test window closes this many seconds after its last run ended; the next run opens it again. `0` keeps it open until the server stops. |
| `LEANQA_RESUME_AFTER_RESTART_S` | `3600` | A run that a stop of the server interrupted (not a crash) runs on by itself when the server starts again, if it stopped within this many seconds. `0`: never; `leanqa resume RUN` does it by hand. |
| `LEANQA_LOAD_MAX_USERS` | `200` | Hard limit on simulated visitors in one load test, whatever an agent or a project file asks. Set only in LeanQA's own environment. |
| `LEANQA_LOAD_MAX_DURATION_S` | `1800` | Hard limit on the length of one load test, in seconds, whatever an agent or a project file asks. Set only in LeanQA's own environment. |
| `LEANQA_STEP_TIMEOUT_MS` | `8000` | **panel.** How long a step waits for an element or an assertion. |
| `LEANQA_NAV_TIMEOUT_MS` | `30000` | How long a page load may take. |
| `LEANQA_PAGE_DELAY_MS` | `500` | Pause between pages and form submissions, so the app under test is not flooded. LeanQA doubles it by itself (up to 10 s) when the app answers HTTP 429. |
| `LEANQA_FIELD_WAIT_MS` | `5000` | The longest one form field waits for the requests it starts. Fields are typed key by key. When a field searches the server and shows suggestions (a city, a product, a select2/selectWoo list), LeanQA waits for the answer and chooses the first real entry instead of moving on. A country that loads its states is waited for before the next field is filled. |
| `LEANQA_SLOW_MO_MS` | `0` | Slow every browser action down by this many milliseconds (for watching). |
| `LEANQA_REAL_INPUT` | `true` | **panel.** Move the mouse to what is clicked and scroll with the wheel, like a person (some frameworks only react to real pointer and wheel events). `false`: instant clicks and script scrolling. |
| `LEANQA_CLICK_LINKS` | `true` | **panel.** Open pages by clicking the link that leads there (client-side routers only run their route code on a click). `false`: open every page by its address. |
| `LEANQA_CDP_URL` | (none) | Attach to your own Chrome instead of starting Chromium: start Chrome with `--remote-debugging-port=9222` and set `http://localhost:9222`. The extension is not loaded in this mode. |
| `LEANQA_TRACE` | `false` | **panel.** Keep a Playwright trace (`.zip`) for failed scenarios. |
| `LEANQA_RECORD_VIDEO` | `false` | **panel.** Record a video of each run. |

### AI (all optional)

| Variable | Default | Meaning |
|---|---|---|
| `LEANQA_AI_MODE` | `minimal` | **panel.** `off`, `minimal` or `full`. See [ai.md](ai.md). |
| `LEANQA_AI_BUDGET_USD` | `0.25` | **panel.** Hard cap per run for paid models. |
| `LEANQA_AGENT_HELP` | `true` | **panel.** Allow a short question to the coding agent that started the run, as the last resort. |
| `LEANQA_AGENT_HELP_TIMEOUT_S` | `300` | How long a run waits for the agent's answer to one request. |
| `LEANQA_AGENT_MAX_QUESTIONS` | `8` | Requests to the agent per run, at most (questions, accounts, queries, ...). |
| `LEANQA_AGENT_WAIT_MAX_S` | `300` | The longest one `wait_run` / `get_run` call holds before answering. |
| `LEANQA_TEXT_MODEL` | (empty) | Text model name. Empty means no text model from the environment. |
| `LEANQA_TEXT_BASE_URL` | `https://generativelanguage.googleapis.com/v1beta/openai` | OpenAI-compatible endpoint of the text model. |
| `LEANQA_TEXT_API_KEY` | (empty) | Its API key. Not needed for `localhost`, `127.0.0.1` or `host.docker.internal`. |
| `LEANQA_TEXT_PRICE_IN` | `0.30` | USD per 1M input tokens (placeholder: set your provider's price, `0` for local). |
| `LEANQA_TEXT_PRICE_OUT` | `2.50` | USD per 1M output tokens. |
| `LEANQA_VISION_MODEL` | `gemini-3.5-flash-lite` | Vision model name. Used only once an API key is set (or the endpoint is local). |
| `LEANQA_VISION_BASE_URL` | `https://generativelanguage.googleapis.com/v1beta/openai` | Endpoint of the vision model. |
| `LEANQA_VISION_API_KEY` | (empty) | Its API key. |
| `LEANQA_VISION_PRICE_IN` | `0.30` | USD per 1M input tokens. |
| `LEANQA_VISION_PRICE_OUT` | `2.50` | USD per 1M output tokens. |
| `LEANQA_VISION_MAX_SIDE` | `1024` | Images and screenshots are shrunk to this many pixels on their longest side before upload. |

Boolean values accept `true`/`false` (also `1`/`0`).

More models (several text and vision models, each with prices) can be added in the panel under
Settings > Models.

## Project settings

Each project has its own settings, edited in the panel (project page) or with
`PATCH /api/projects/{id}` and `{"settings": {...}}`.

| Setting | Default | Meaning |
|---|---|---|
| `setup_steps` | (none) | YAML list of steps run before every scenario, for example a login. See [scenarios.md](scenarios.md#setup-steps-log-in-before-every-scenario). |
| `audits` | all | Which page audits run automatically: `a11y`, `perf`, `layout`, `images`, `links`, `seo`, `security`, `i18n`, `visual`, `network`, `html`. |
| `auto_audit` | `true` | Audit every page a scenario reaches. Turn off to run only what scenarios ask for. |
| `allow_destructive` | `false` | Also test forms that look destructive (delete, pay, ...). |
| `mailbox_url` | (none) | Address of the project's test mailbox (a mail catcher such as Mailpit) when it is not on this machine. Steps that read mail contact only this address and this machine. |
| `check_external_links` | `false` | Also check links to other websites. |
| `seo_behind_signin` | `false` | Also report search-engine findings (meta description, h1) on sign-in pages and pages seen signed in. A missing title or viewport tag is reported everywhere. |
| `visual_threshold` | `0.03` | Share of changed pixels above which a page counts as visually different. |
| `locale` | (browser default) | Browser locale, for example `fa-IR`. |
| `timezone` | (browser default) | Browser time zone, for example `Asia/Tehran`. |
| `pace` | (`LEANQA_PAGE_DELAY_MS`) | `fast` (no pause), `normal` (0.5 s) or `gentle` (2 s, also fewer link checks at once) between pages and form submissions. |
| `close_dialogs` | `true` | Close harmless dialogs (install prompts, cookie banners, newsletters, tours) so the page under them is tested. Dialogs that confirm an action with side effects are never answered. Turn off when your scenarios test those dialogs. |
| `keep_app_running` | `false` | Leave the app running after a run that started it. |
| `start_timeout_s` | `120` (`600` for docker compose) | How long to wait for a started app to answer. |
| `explore_clicks` | `true` | Click every page's buttons, tabs, menus and dialogs while exploring. |
| `max_clicks` | `200` | Most controls clicked per run. |
| `auto_signin` | `true` | Sign in by itself when the start page asks. |
| `check_api` | `true` | Check the app's own API calls (leaks, secrets, invalid JSON, errors with 200, slow calls, data without sign-in). |
| `real_input` | (global) | Move the mouse and scroll with the wheel like a person. Off: instant clicks and script scrolling. |
| `click_links` | (global) | Open pages by clicking their link. Off: open every page by its address. |
| `field_wait_ms` | (global) | How long one form field may wait for the requests it starts, for this project only. |
| `ai_mode`, `ai_budget_usd`, `agent_max_questions` | (global) | AI use for this project only. |
| `headless`, `show_bar`, `lock_input`, `step_timeout_ms`, `nav_timeout_ms` | (global) | Browser behaviour for this project only. |
| `signin_from_code` | `true` | On a local app (`localhost`, `127.0.0.1`, `*.test`, ...), try the accounts, fixed verification code and invite code found in the project's seeders, config and tests before asking. See [scenarios.md](scenarios.md#signing-in). |
| `form_values` | (none) | Test values by field: a word of the field's name or label → the value to type. Used before anything generated. |
| `testid_attribute` | (none) | The attribute the app writes its test ids in, for example `data-test` or `data-cy`. Unset: LeanQA tries `data-testid`, then `data-test`, `data-cy`, `data-qa` and `data-test-id`. |

Values are checked when saved: an unknown key or a wrong value is refused with the allowed values.
Coding agents read and change them with `get_settings` and `update_project_settings` (MCP); other
projects keep their own.

The project's URL and start command are fields of the project itself (also editable in the panel).

A `leanqa.yml` in the project's root (or the same keys passed as `settings` to `run_project`,
`test_website` or `leanqa run --settings`) declares how to start the app, test accounts per role,
allowed hosts, routes and report options, so runs need no answers. Its values win over the settings
above. See [project-file.md](project-file.md).

## Data folder

Everything LeanQA stores is in `LEANQA_HOME` (default `~/.leanqa`, `/data` in Docker):

```text
~/.leanqa/
├── leanqa.db        SQLite database: projects, scenarios, runs, results, issues, permissions,
│                    models added in the panel, remembered heals, the AI answer cache, AI usage
├── artifacts/
│   └── <run id>/    screenshots, visual diffs, traces and videos of that run
├── baselines/
│   └── <project id>/  accepted screenshots for visual regression
└── profiles/        one browser profile per project (project-<id>), kept between runs; run-* folders are
                     temporary (another LeanQA process held the profile) and removed after 12 hours
```

Deleting a run in the panel deletes its artifacts. Deleting the folder resets LeanQA completely.
API keys added in the panel are stored in `leanqa.db` in plain text, protected only by your user
account's file permissions; keys from `.env` stay in `.env`.
