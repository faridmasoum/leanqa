# Contributing to LeanQA

Thank you for helping. Bug reports, false-positive reports (with the page, if you can share it), new
framework detectors and new checks are all welcome.

## Development setup

You need Python 3.11+, [uv](https://docs.astral.sh/uv/) and Git. Node.js (LTS) only if you change the
web panel.

```sh
git clone https://github.com/faridmasoum/leanqa.git
cd leanqa
make install      # .venv + editable install with dev tools + Chromium
make test         # pytest in parallel: unit and end-to-end tests in a real (headless) browser
                  # (TEST_WORKERS=4 make test for fewer workers, TEST_WORKERS=0 for one process)
make lint         # ruff
make up           # the panel on http://localhost:7878
```

Without `make`: `uv venv --python 3.12 && uv pip install -e ".[dev]" && .venv/bin/leanqa install-browser`,
then `.venv/bin/pytest -q -n auto` and `.venv/bin/ruff check src tests`.

Use a separate data folder while developing so your real projects are not touched:
`LEANQA_HOME=/tmp/leanqa-dev .venv/bin/leanqa up`.

### The web panel

The panel is a React + Vite app in `web/`. Its build output goes to `src/leanqa/web_dist/`, which is
committed so that installing from Git works without Node.js.

```sh
cd web
npm ci
LEANQA_API=http://127.0.0.1:7878 npm run dev   # dev server, proxies the API to a running LeanQA
npm run build                                  # writes src/leanqa/web_dist/
```

Commit the rebuilt `web_dist` together with panel changes.

## Where things live

```text
src/leanqa/
├── cli.py              the `leanqa` command (up, run, analyze, doctor, install-browser, mcp, version)
├── config.py           settings (LEANQA_* environment variables)
├── core.py             projects, scenarios, the run queue, permissions, questions, starting the app
├── db.py               SQLite storage
├── server/app.py       REST API, WebSockets, live view, local-only protection, serves the panel
├── mcp/server.py       MCP tools and the instructions shown to coding agents
├── mcp/protocol.py     the agent protocol: request kinds, capabilities, states, report lines
├── engine/
│   ├── runner.py       executes scenario steps, auto-audits pages, records results
│   ├── locator.py      targets -> Playwright locators, local healing, AI fallback
│   ├── crawler.py      breadth-first crawl
│   ├── browser.py      Chromium lifecycle, extension, permissions
│   ├── context.py      per-run state, screenshots, issue de-duplication
│   ├── progress.py     percent done and time left of a run, without AI
│   ├── js.py           JavaScript evaluated in the page
│   ├── shared.py       one shared site: a lock, and a snapshot of its state before and after a run
│   └── checks/         monitor.py (console/network), page.py (audits), forms.py, flows.py,
│                       api.py (the app's own API calls), hosts.py (`also_hosts`: the app's other hosts)
├── load/               load and stress tests: model.py (the plan), engine.py (simulated visitors),
│                       metrics.py (what is measured), run.py (connects a test to a run)
├── scenarios/          model.py (the YAML format), generator.py (smart packs, goals, AI planning),
│                       reference.py (format description), export.py (pytest export),
│                       scope.py (testing one part of a project only)
├── analyzer/           detect.py (languages, frameworks, start command), routes.py,
│                       tests_import.py (test translation), treesitter.py (code outline)
├── ai/                 router.py (the ladder, cache, budget), client.py (OpenAI-compatible client)
├── reports/            HTML, JUnit XML and JSON reports
├── extension/          the companion Chrome extension (plain JS)
├── vendor/axe.min.js   bundled axe-core
└── web_dist/           the built panel
tests/
├── fixtures/demo_site/ a deliberately buggy shop used by the end-to-end tests
└── test_*.py
```

## How to add a page check

1. Write an `async def audit_xxx(page, ctx)` in `src/leanqa/engine/checks/page.py`. Put any JavaScript
   it needs in `engine/js.py`.
2. Report findings with `await ctx.add_issue(kind, severity, title, description, page=page,
   highlight=css_selector, details={...}, fingerprint="xxx|...")`. Use an existing `kind` (see
   `docs/api.md`) and a fingerprint that identifies the same problem across pages when it is a
   site-wide problem, so it is reported once.
3. Register it in `AUDIT_FUNCS` (and in `PER_VIEWPORT` if the result depends on the screen size), and
   add its name to `AUDITS` in `scenarios/model.py`.
4. Choose the severity honestly: if the check is a heuristic that can be wrong, use `low`.
5. Plant the defect in `tests/fixtures/demo_site/server.py` (and in its `BUGS` list) and assert that it
   is found in `tests/test_e2e.py`. Document it in `docs/checks.md`.

Checks that need several page states (like `keyboard_nav`) go in `checks/flows.py` and become a new
action: add it to `ACTIONS` in `scenarios/model.py`, handle it in `engine/runner.py` (`_execute`), list
it in `SMART` in `scenarios/export.py`, describe it in `scenarios/reference.py`, and optionally make a
smart pack for it in `scenarios/generator.py` (`SMART_PACKS`, and `GOAL_KEYWORDS` so plain-language
goals find it).

## How to add a framework detector

In `src/leanqa/analyzer/detect.py`:

- Node packages: add `"package-name": ("Display name", default_port)` to `NODE_FRAMEWORKS`, or to
  `NODE_TESTS` for test tools.
- Python packages: `PY_FRAMEWORKS` / `PY_TESTS`.
- Other ecosystems: a line in `OTHER_MARKERS` (`(file, text that must appear, name, default port)`) or
  `OTHER_TESTS`.
- How to start it: add a branch to `detect()` that appends `{"command", "port", "source"}` to `starts`.

Routes come from `analyzer/routes.py`: add a regular expression to `DECLARATIONS` for route
declarations, or extend `_file_routes` for file-based routing. Add a small fake project to
`tests/test_analyzer.py` that proves the detection.

## How to add a test-suite translator

`src/leanqa/analyzer/tests_import.py` translates browser tests line by line:

- `TEST_FILE` decides which files are tests, `BROWSER_HINT` which of them drive a browser.
- `LOCATORS` maps locator calls to LeanQA targets, `ACTION` / `ACTION_MAP` map actions, `GOTO`
  navigation, and `_expectation` assertions.
- Unknown statements must be skipped, not guessed. A translated scenario that is wrong is worse than
  a missing one.

Add a sample to `test_translate_cypress_selenium_and_python` (or a new test) in
`tests/test_analyzer.py`.

## Pull requests

- Keep changes focused; one topic per pull request.
- `make check` (`make lint` and `make test`) must pass on your machine before you push, and `make web` when you
  changed `web/`. No hosted run starts on a push or a pull request: the CI workflow (Python 3.11, 3.12 and 3.13, and
  the panel build) is started by hand, `gh workflow run CI --ref BRANCH`, when a check on Linux is wanted.
- Add or update tests and docs for behaviour changes.
- Keep user-facing text plain and short; it is read by beginners and by agents that pay per token.

## Security issues

Do not open public issues for vulnerabilities; see [SECURITY.md](SECURITY.md).
