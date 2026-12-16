# Getting started

This page takes you from nothing to a first list of defects. Pick one of three ways to install, then
run your first test. If anything goes wrong, see [troubleshooting.md](troubleshooting.md).

You need one of:

- **macOS or Linux** with a terminal (the installer sets up everything else, including Python), or
- **Docker** (any OS, including Windows), or
- **Python 3.11+, uv and Git** if you want to work on LeanQA itself.

## Path 1: the one-line installer (macOS / Linux)

Open a terminal and paste:

```sh
curl -fsSL https://raw.githubusercontent.com/faridmasoum/leanqa/main/install.sh | sh
```

The script installs [uv](https://docs.astral.sh/uv/) if you do not have it, installs the `leanqa`
command in its own isolated environment, downloads the Chromium build LeanQA drives, and then asks
whether to start the panel. The end of its output looks like this:

```text
==> Installing LeanQA from git+https://github.com/faridmasoum/leanqa
...
Installed 1 executable: leanqa

==> Downloading Chromium for LeanQA (a few hundred MB on disk; the first time takes a while)
...
LeanQA 0.1.0 is installed.

Start the panel:     leanqa up          (then open http://localhost:7878)
Test a running app:  leanqa run http://localhost:3000
Check the setup:     leanqa doctor

Start LeanQA now? [Y/n]
```

If it says the install folder is not on your `PATH`, run `uv tool update-shell` and open a new terminal.

Running the same command again upgrades LeanQA. Options:

| Variable | Effect |
|---|---|
| `LEANQA_SOURCE` | What to install. Default `git+https://github.com/faridmasoum/leanqa`. A local folder works too. |
| `LEANQA_NO_START=1` | Do not ask to start the panel at the end. |

**Windows (PowerShell).** An equivalent script exists. Native Windows is not tested yet; Docker or WSL
are the recommended options on Windows.

```powershell
powershell -ExecutionPolicy ByPass -c "irm https://raw.githubusercontent.com/faridmasoum/leanqa/main/install.ps1 | iex"
```

Check the installation at any time:

```text
$ leanqa doctor
✓ Python 3.12.13
✓ Chromium browser is installed
✓ Data folder is writable: /Users/you/.leanqa
✓ Port 7878 is free
✓ Companion browser extension is bundled
AI mode: minimal. Text model: none. Vision model: none (set LEANQA_VISION_API_KEY). AI is optional;
every check works without it.
✓ node found
✓ docker found
✓ git found
```

## Path 2: Docker

```sh
git clone https://github.com/faridmasoum/leanqa.git
cd leanqa
docker compose up -d
```

The first start builds the image (several minutes; the image is about 4 GB because it contains the
browser and its system libraries). Then open <http://localhost:7878>.

```text
$ docker compose exec leanqa leanqa doctor
✓ Python 3.12.3
✓ Chromium browser is installed
✓ Data folder is writable: /data
! Port 7878 is in use (LeanQA may already be running)
✓ Companion browser extension is bundled
...
```

(The port warning is expected: the panel itself is using the port.)

Inside Docker, test apps that run on your computer through `http://host.docker.internal:PORT`
instead of `http://localhost:PORT`. Details, including how to give the panel access to your code:
[docker.md](docker.md).

## Path 3: from source (for contributors)

```sh
git clone https://github.com/faridmasoum/leanqa.git
cd leanqa
make install      # uv venv + editable install with dev tools + Chromium
make test         # optional: the test suite (a few minutes, in parallel)
make up           # the panel on http://localhost:7878
```

Without `make`:

```sh
uv venv --python 3.12
uv pip install -e ".[dev]"
.venv/bin/leanqa install-browser
.venv/bin/leanqa up
```

The built panel is committed in `src/leanqa/web_dist/`, so Node.js is only needed if you change the
panel (`make web`). See [CONTRIBUTING.md](../CONTRIBUTING.md).

## Your first test

### In the panel

1. Start it: `leanqa up`. The terminal prints:

   ```text
   LeanQA 0.1.0  panel: http://127.0.0.1:7878   MCP for agents: http://127.0.0.1:7878/mcp
   data: /Users/you/.leanqa   stop with Ctrl+C
   ```

   A browser tab opens on the panel (use `--no-open` to prevent that).
2. **Add a project.** Choose the folder of your code with the folder picker, give the URL where the
   app runs (for example `http://localhost:3000`), or both. With a folder, LeanQA reads the code (no AI)
   to find the stack, the start command, the routes and your existing browser tests.
3. **Review the scenarios.** A new project starts with your own browser tests (translated) and
   LeanQA's smart checks: explore every page, phone and tablet layout, forms, keyboard, unknown
   addresses, slow connection, back/forward/reload. Turn off what you do not want.
4. **Press Run.** Watch the browser in the live view and the issues as they appear. If LeanQA wants to
   start your app or submit test data into forms, it asks first (Allow once / Always allow for this
   project / Deny).

### In the terminal

```sh
leanqa run http://localhost:3000
```

Useful options: `--goal "forms"` (only what you ask for), `--yes` (pre-approve starting the app and
submitting forms), `--headed` (show the browser), `--report report.html` (also `.xml` for JUnit and
`.json`), `--ai off`. To test one part: `--path /admin/*` (repeat for several), `--check a11y`
(repeat; `--check scenarios` runs the scenarios alone), `--selector "#main"`, `--follow-links`. The
summary then says whether every requested check ran. The exit code is 1 when the run failed, so it
works in CI.

### The demo site (no app of your own needed)

The repository contains a small shop with deliberate bugs. From a clone of the repository:

```sh
python3 tests/fixtures/demo_site/server.py 8765 &
leanqa run http://127.0.0.1:8765 --yes
```

Trimmed output of a real run:

```text
Explore every page and audit it
    high     Accessibility: Images must have alternative text
    medium   Broken image: hero-missing.png
    medium   Link is broken (404): http://127.0.0.1:8765/sale
    medium   Console error: Failed to initialise analytics: missing key
    high     Server error 500 on GET http://127.0.0.1:8765/api/items
    high     Uncaught JavaScript exception: undefinedFunctionCall is not defined
    medium   Unrendered placeholder visible to users: {{ company.founded }}
    medium   Right-to-left text is laid out left-to-right
  ✓ crawl {depth: 3, max_pages: 25} visited 7 pages

Phone layout
    medium   Page scrolls sideways on mobile (1046px too wide)
  ✓ crawl {audits: [layout, a11y, images, visual], depth: 2, max_pages: 12} visited 7 pages
...
Forms survive bad input
    low      Form “Send message” accepts an empty submission
    medium   Form “Send message” accepts an invalid email address
    critical Form “Send message” executes injected markup (XSS)
  ✓ fuzz_forms {max_forms: 8} tested 2 forms
...
FAILED  8/8 scenarios, 7 pages, 17 issues, 38s. AI: 0 calls, $0.0000.
```

"8/8 scenarios" passed, but the run is marked FAILED because critical and high issues were found.
Stop the demo with `kill %1` (or close the terminal).

## Next steps

- Write your own user journeys: [scenarios.md](scenarios.md)
- What each check reports: [checks.md](checks.md)
- Let your coding agent use LeanQA: [agents.md](agents.md)
- Add a cheap or local model (optional): [ai.md](ai.md)
- All settings: [configuration.md](configuration.md)
