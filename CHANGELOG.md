# Changelog

All notable changes to LeanQA are listed here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and versions follow
[Semantic Versioning](https://semver.org/). Before 1.0, a minor version can change behaviour.

The agent protocol (MCP) has its own version, shown by `connect` and `/api/meta`. It is still `1`: every
change below only adds to it.

## [Unreleased]

## [0.3.0] - 2026-12-27

### Added
- The speed audit measures first contentful paint, total blocking time, interaction to next paint (after a click
  or a key press), long tasks and the JS heap, each re-measured and judged on the median like LCP.
- `budgets:` in `leanqa.yml` sets a project's own limits (LCP, FCP, INP, TBT, CLS, TTFB, page weight, request
  count, script size), also per path pattern. A budget replaces the built-in limit for its metric.
- The scenario step `throttle` (`slow-3g`, `fast-3g`, `slow-4g`, `offline`, or a CPU slowdown) slows the rest of a
  scenario; speed findings made under it say so and are kept apart from normal ones.
- Opt-in checks `offline` (works offline, or breaks when the connection drops), `unused_code` (JavaScript and CSS
  loaded but not run, per file) and `memory` (memory that keeps growing as a page is opened again and again).
- `inspect_page(url)` (MCP) looks at one page the way a browser's developer tools do, read-only: title and
  structure, speed numbers, every request, console messages, the names and flags of cookies and storage keys
  (never their values), and files with the markup, the visible text, the accessibility outline and a screenshot.
  The scenario step `inspect: name` does the same at any point of a journey.
- `get_artifact(run_id, name)` (MCP) reads a run's files through the server: the list, a screenshot as an image,
  a text file in parts with a search. It works when LeanQA runs in a container.
- Every run keeps a log of its requests (`network.jsonl`; `capture_network: off | summary | full`, `full` also
  writes `network.har`). The run summary carries `network`: totals, request types, slowest and largest requests,
  pages, and API endpoints with p50 / p95 timings and error counts. No body and no header value is kept.
- The `network` audit (on by default) finds text sent uncompressed, static files without caching, slow first
  bytes, redirect chains, the same request three times, images heavy on the wire, a page made mostly of
  third-party bytes, and many requests over HTTP/1.1.
- A failed step and an issue about the page keep the page's markup (password and token fields emptied, long
  inline scripts left out); `get_issue` shows the file. `capture_html: off | failures | issues`.
- `capture_console: all` keeps every console message in `console.jsonl`; the default keeps the errors there.
- The MCP server teaches its own use. `get_guide(topic)` and the resources `leanqa://guide/<topic>` serve nine
  short topics with real replies (`quickstart`, `flow`, `requests`, `checks`, `scenarios`, `load`, `errors`,
  `report-fields`, `recipes`); the prompts `test_my_site`, `verify_fix`, `speed_review` and `triage_failures` name
  the calls for common jobs. `/llms.txt` lists the topics and `GET /llms/<topic>.md` serves one.
- Every MCP tool has a title and hints (read-only, destructive, idempotent, reaches outside), and its schema names
  the values a parameter takes (`severity`, `min_severity`, `origin`, `format`, `cause`, load `kind`, `signin`)
  and the types of `settings`, `changed_files` and `routes`.
- A failed tool call ends with `CODE:` (one of ten fixed codes such as `not_found`, `invalid_scenario`,
  `needs_user_consent`, `wrong_state`) and `NEXT:` (the call or action that resolves it).
- `start_load_test` says `LIMIT:` when it runs fewer visitors than asked.
- `test_website` (also `POST /api/agent/test` and `leanqa run --signin`, `--skip-check`) takes `signin`
  (`skip`: never sign in and never ask for an account; `ask`: ask whatever the goal says) and `skip_checks` (check
  names to leave out, after `checks`, the defaults and the goal's additions are worked out).
- The run summary carries `host` (`load_start`, `load_max`, `load_end`, `cpus`, `busy`): how loaded the machine
  was while the run measured timings. The report says `HOST:` when it was busy.
- The run summary carries `active_ms` and `waited_ms` beside `duration_ms`, `writes.blocked` and
  `writes.left_alone`, `unverified_expectations`, and `requested_not_opened`.
- `leanqa install-mcp` registers LeanQA's MCP server with a coding agent in one line: a command-line agent
  (`.mcp.json` in the folder, or `--scope user` through the client's own `mcp add`), Cursor, Windsurf, VS Code,
  Codex and Gemini; `--list` shows the client ids, `--stdio` and `--print`. Other servers in the file are kept, and the file is backed up once.
- `leanqa doctor` ends with "Agent connection": whether LeanQA or another program answers on the port, whether
  `/mcp` answers `initialize`, every agent config naming `leanqa` for sessions in the folder (and its port), a
  stdio command not on `PATH`, and a command-line agent project entry still to approve or declined, each with its fix.
  The same checks: MCP tool `doctor` and `GET /api/doctor`.
- Sign-in without a password: a role's `cookie_command` (any stack) or `via: wp-cli` with `cookie_user`
  (WordPress) prints the session cookies; `commands.wp` says how wp-cli runs (`ssh ...`, `docker exec -i ...`).
- `shared:` for one site and several testers: `lock` (`local`, `wp-option` across machines, or `command`), a
  `snapshot` of options and table rows before and after the run (rows added to third-party plugin tables
  included), and `restore: options | rows`; `leanqa restore RUN`. A run that never got the lock ends
  `incomplete` with "Shared site: NOT STARTED".
- `network.client_address`: each conversation (scenario, `each:` row or run) sends its own `X-Forwarded-For` from
  a pool to the app's origin only, so per-IP rate limits count per conversation; the rate-limit back-off is kept
  per address. Scenario key `client_address`; load-test visitors get one each.
- Harness problems apart from app defects: `harness_problems`, `failure_split` and a `FAILURES: App defects N ·
  Harness problems M (...)` line; MCP tool `set_failure_cause` moves a failure to its right cause.
- `reload_keeps: [TARGET, ...]`: reload the page and check each region shows what it showed before. A region that
  went back to its defaults fails the step and is reported as a high `state` issue (input kept only in memory).
- `wait_for: {url: /part}` waits for the address, the same as `wait_until: {url: /part}`.
- `expect_no_failures: [/public/v1, /api/shop/*/live]`: fails when a request to one of these addresses answered 400
  or more, or got no answer, since the scenario started, and lists them. Paths a goal names are added as this step
  to the journeys planned from it.
- A goal that names a journey, given with `paths`, is planned inside those paths when a text model is configured;
  without one, `test_website` starts nothing and returns a scenario stub to fill in.
- Runs that a stop of the server interrupted run on by themselves when it starts again
  (`resume_after_restart_s`, default one hour). `leanqa resume RUN` asks the running server. `/api/health` says
  how many runs are active.
- A project's test window closes after `window_idle_s` (default 300) with no run; the next run opens it again.
- `python -m leanqa` runs the command; `leanqa doctor` says where the command is, which runs a restart would
  interrupt, and which addresses more than one project tests.
- `GET /mcp` with `Accept: text/event-stream` gets a quiet event stream (for clients that open it first).
- `wait_until: {settled: true}` waits until an SPA's router stops changing the address and the page is quiet.
- `also_hosts` in `leanqa.yml`: the pages a run opened are opened on the app's other addresses too, and buttons
  or links shown on one host only are reported. Each scenario result records the host it ended on.
- `signin.roles.<role>.storage_state`: a saved browser session signs a role in without the form (for a login
  page with a captcha); `check_url` proves it still works.
- `update_project_settings` takes `leanqa.yml` blocks (`signin`, `forms`, `scope`, `audits`, ...) and keeps
  them with the project, over its file.
- Scenario results list the checks that ran (`checks`). The report says which elements of an issue were fixed
  since the last run and how many remain ("Partly fixed"), and get_issue lists them.
- A failure cause `tool` (`leanqa_problems` in `get_run_summary`): the browser shows what a check looked for,
  but LeanQA's own lookup missed it.
- `stable_ms` on `wait_until`, `expect_no_text` and `expect_hidden`: the state must hold that long without a
  break. A "gone" check that passes while the page still has requests in flight says so in its step note and
  in the run's notices.
- An opt-in `flicker` check: headings and status lines that go blank during a scenario click's requests and then
  come back.
- A `console` check name: opens the pages in scope and runs nothing else (console errors and failed requests are
  watched on every page anyway).
- `fresh: true` on a scenario: a new tab with the storage of every opened site cleared; a signed-in run keeps
  only its sign-in.
- `save_scenarios` on `test_website`: keeps the given scenarios in the project. Without it the report says they
  were not saved.
- A failure cause `environment` (`environment_problems`): the address did not answer fully twice (a tunnel's or
  proxy's error page, a load that timed out).
- `delete_project` (MCP) and `leanqa projects list` / `leanqa projects rm <id>`.
- `GET /mcp` and the server's root page name the MCP address, the plain HTTP calls and `/llms.txt`, for an agent
  that reached the server without its tools.
- `get_run_summary` lists every screenshot of the run (name and full path) and the run's artifacts folder; the
  text report lists the steps' screenshots, the JSON and HTML reports list them too.

- `leanqa install-mcp --list` prints the supported client ids and names, then stops.
- The panel can start a load test: a "Load test" button on the project page opens a form (kind, users, duration,
  pages, and a confirmation that the site may be load-tested). New routes `POST /api/projects/{id}/load` and
  `GET /api/load/defaults`.
- The `html` audit (on by default) reads the served source and reports duplicate ids, a missing doctype, `lang` or
  charset, misnested or unclosed tags and deprecated elements.
- The `seo` audit checks canonical links, a `noindex` page linked from the navigation, Open Graph tags, hreflang,
  JSON-LD that does not parse, `robots.txt` that blocks the whole site, and `sitemap.xml`.
- The `security` audit checks recommended headers, `Referrer-Policy: unsafe-url`, weak Content-Security-Policy
  values, SameSite on cookies, CORS with credentials, subresource integrity, `target="_blank"` without `noopener`,
  and GET-only probes of the project's own host for exposed `.env`, `.git`, `.DS_Store`, server-status, phpinfo and
  backup files (values are never reported; soft-404 sites stay clean).
- The `api` audit validates observed JSON answers against the app's OpenAPI document (new dependency `jsonschema`),
  reports GraphQL errors inside a 200 answer and open GraphQL introspection (one GET; a POST only when side effects
  are approved), and flags an endpoint with a high 5xx rate. The run summary has a per-endpoint table,
  `api.endpoint_table`.
- WebSocket checks on the app's own host: a connection that fails, an abnormal close code and an error frame.
- Scenario steps `expect_cookie`, `expect_storage`, `expect_no_console_errors`, `expect_download` and `mailbox`
  (a local Mailpit or MailHog, set with the new project setting `mailbox_url`).
- Text in images is read on this machine with the optional extra `leanqa[ocr]` (RapidOCR on ONNX Runtime, models in
  the wheel, no download and no model service). Without it a vision model reads the image, then an agent that views
  images, else the result says nobody could. `leanqa doctor` and `get_ai_status` say who reads images.
- The scenario step `expect_image_text` checks words that are only drawn in pixels (a banner, a canvas, a chart).
- A failed step lists the text on its failure screenshot that the page's markup does not hold (`screen_text`), and a
  visual difference names the words that changed; both use local OCR only, never a model.
- `get_artifact(run_id, name, ocr=true)` (MCP) returns the text read in a saved image instead of the image.
- The `images` audit also files, one issue per page and rule: a file that weighs more than 2 bytes per shown pixel,
  a PNG, JPEG or GIF of 100 KB or more where WebP or AVIF would be smaller (info), an animated GIF of 200 KB or
  more, pictures with no reserved space (naming the layout shift the speed audit measured), lazy pictures in the
  first screen, heavy eager pictures far below it (info), and, with local OCR, text inside a picture that has no
  text alternative.
- `get_load_stats` lists the status codes of every stage (`answers: 200×1840, 409×35, 503×2`), and of the stage in
  progress while the test runs.
- `leanqa doctor` and `connect` print the complete command to paste when the command-line agent has no LeanQA entry.

### Changed
- Deployment-only findings (robots.txt, sitemap, canonical, Open Graph, recommended headers) are not filed on a local
  address; coverage lists them as left for the deployed site.
- A finished run report always has a `NEXT` line, also when there is nothing new to fix. `PROGRESS` is printed
  only while a run is going.
- `leanqa wait` exits 2 for a run a person paused (it was 1) and 6 for an incomplete run (it was 1).
- A value outside a parameter's fixed set (for example `severity="urgent"`) is now refused by the schema with the
  list of valid values, before the tool runs.
- `cancel_run` on an unknown run id answers `not_found` (it said "Cancel requested").
- What a goal rules out is honoured: "skip sign-in" and "public pages only" skip sign-in, "do not submit or fuzz
  forms" and "read-only" plan no forms check. A negated phrase no longer plans what it names.
- Without `approve_side_effects`, no forms check is planned unless the caller names it (`checks=[..., "forms"]` or
  the goal); the plan note says how to get it. A `forms.submit` declaration in `leanqa.yml` counts as approval.
- Without approval, LeanQA's exploring clicks change no data: a button whose label says it changes data in one click
  (Mark done, Dismiss, Approve, Send, Review, Save and the like) is not clicked, and a POST, PUT, PATCH or DELETE
  started by an exploring click is held back in the browser. Sign-ins, beacons and writes the page sends by itself
  pass; steps of a scenario the caller wrote run as written. The report says `WRITES HELD BACK:`.
- A failed check that a model wrote is an app defect only if the same check held before (in the run or in an
  earlier run of the project). Otherwise it is filed as an "unverified expectation" (cause `scenario`,
  `details.unverified`) and counted apart (`UNVERIFIED:` in the report).
- A timing issue (LCP, CLS, server response time, a slow GET API call) is filed only after two more measurements;
  the median decides and the samples are attached. A write is never sent again ("measured once"). On a busy machine
  (load per CPU above 1.5) timing issues are filed as info.
- Waiting for a sign-in, a permission or the coding agent is shown apart from testing time: in the progress line,
  the final report and the panel ("Testing … · Waiting …").
- A run whose only failures are harness problems (the scenario as written, LeanQA, the environment) is
  `incomplete`, not `failed` (`summary.harness_only`); `leanqa run` exits 2 for it, and JUnit marks those
  scenarios skipped with the reason.
- A request step that could not be sent, or that the app answered with an unexpected 429, is an environment
  problem rather than an app defect.
- A goal that names nothing known audits the start page only; the whole site is audited for an empty goal. A goal
  that describes a journey ("a dish can be opened and added to the cart, and the cart shows it") is planned as one,
  or, with no text model, stops with a scenario stub written from it. A crawl a goal asked for stays under the
  start page's folder.
- A goal-driven run on a public start page, with no role declared and a goal that does not mention signing in,
  leaves sign-in pages alone (notice `signin-not-needed`) instead of asking for an account.
- A goal that does not ask for forms answers the form permission with no instead of asking; with forms declined,
  chat launchers and controls whose click sent data are not clicked.
- Analytics beacons (sendBeacon, `/trail`, `/collect` ...) are counted apart from data writes.
- `answer_permission` also takes the id as `request_id`; the PERMISSION line spells the call, and a request still
  open after a second report says the last answer was not recorded.
- The headline counts what `list_issues` lists: `New: 9 groups (76 findings)`, then what the default list leaves
  out (below the minimum severity, third-party or site-wide). Grouped `list_issues` says how many findings its
  groups cover; `get_run_summary` has `new_groups` and `new_findings`.
- A run whose own scenario is `incomplete` (no check after its last action) and where nothing failed ends as
  `incomplete`, not `passed`. The exit code stays 0. A journey planned by a model must end on a check.
- Of several visible controls with the same name, an action takes the one nearest the element the previous step
  acted on, and the step says which (`nth`).
- A folder inside another project's folder (or around it), tested at the same address, uses that project.
- The REST access line counts routes that only need review (they answer signed out and no public list is set)
  apart from those that answer a caller below their owner.
- Text checks, `wait_until`, failure quotes and blank-page checks look into open shadow roots. A target aimed
  into a closed shadow root fails and says the root is closed.
- A scenario whose last click, fill, select or press is not followed by a check ends as `incomplete` (counted
  apart; the run does not fail for it).
- A click that opens a panel which stays empty (only its header) for a second fails its step.
- Without `audits.api_access.public`, a REST route that answers signed-out callers is medium and marked
  "needs review" instead of a blocking high. Public patterns match with or without `/wp-json`.
- Without `scope.scripts`, scripts of other WordPress plugins and themes are third party when the plugin
  under test is known from its code.
- `goto` waits for an SPA route to settle and its note says when the app moved to another path; a run's
  `paths` include the page the app moved to. An empty crawl says which rule left its start page out.
- Accessibility findings in the shared header, navigation, sidebar or footer are one issue per site, listed
  under "Shared layout"; a finding made after a click names the click.
- An issue an earlier run of the project found is no longer counted as new when no baseline is accepted,
  even if that run tested other paths.
- Time to first byte and largest contentful paint measured on a local development server are information only.
- Broken images under one storage folder on every page become one environment hint ("storage link missing?").
- A role blocked at sign-in (a captcha) is reported as NOT TESTED with its skipped scenarios.
- The SCOPE line names the given scenarios next to the checks (`checks: scenarios (3), a11y`).
- A check named in `checks` that ran on no page is named in the coverage verdict with its reason; `keyboard`,
  `slow_network`, `nav_resilience` and `not_found` named next to given scenarios run in one added scenario.
- An unknown name in `checks` is left out with the closest known one and the other checks run; only a list with
  no known name stops, and it lists the checks once.
- An unknown step name LeanQA has under another form points to it (`wait_for_url` → `wait_until: {url: ...}`).
- The note for a folder that is new at an address another checkout used says it was matched by its folder.
- The build line reads git from the checkout that serves the address (found from the process on a local port);
  a run bound only by its address whose server cannot be traced shows no commit instead of another checkout's.
- Each run's report names the `leanqa.yml` it read; `connect` shows it and its key settings.
- A text check whose only match is the message the scenario typed waits for the app to write it, and passes
  as weak evidence (step note and run notice) if it never does.
- A failure shows the start and the end of a long page or region, so the newest chat messages are in it.
- Each run starts with the site's storage cleared, and sessionStorage is cleared between scenarios; a signed-in
  run puts back only the keys it had right after signing in. A scenario whose first check fails names the keys
  earlier scenarios left on other origins (`fresh: true` clears them).
- A run reads the project's folder again when a source file changed after the stored analysis.
- A `fill` whose field changed its placeholder or label since an earlier step uses that same field (healed).
- A widget host of no size whose shadow content is shown counts as visible; an element that exists but is not
  drawn is reported as such, not as missing.
- A click waits for the page it opens up to the navigation timeout, not the step timeout.
- A `goto` that times out or gets a gateway's error page (502-504, 520-530) is tried once more after 2 s.
- The WordPress REST index is tried three times and the reason it was not used is reported. The code analysis
  reads routes built from local variables, concatenation, loops over literal lists, `WP_REST_Server`
  constants and `array('POST')`. The calls it could not read are a run notice and are listed by `get_coverage`,
  with the routes left out as public.
- A REST route that is public in its code (`__return_true`) or that the signed-out page itself called raises
  no "needs review" issue; POST-only routes skipped by `methods: read` are marked untested.
- An unknown dialog open when a page loads is one info issue and one notice per run.
- An `APP_URL` on the default port keeps its form (`http://localhost`, not `http://localhost:80`); a run that
  finds nothing at a stored address says where the address came from and how to change it.
- Issues of other origins are listed after the project's own, marked `counted: false` with the reason;
  `run_issues` adds `by_origin`.
- Security: the live-event and screen-stream WebSockets (`/ws`, `/ws/runs/{id}/screen`) check the `Host` and
  `Origin` headers like every HTTP route, so a web page open in the browser can no longer connect to them.
- Security: `update_project_settings` asks for `user_confirmed=true` before it saves a project-file block that
  turns on or gives a shell command (for example `commands.allow`, `app.start`, a role's `cookie_command`, a
  shared-site lock command).
- Security: a start command given by an agent (`set_project_context`) or found by analysis is stored only when it
  is an ordinary dev-server command. Anything else needs `user_confirmed=true` and is shown as a suggestion.
- Security: the data folder is created with mode 0700 and the database with 0600 (POSIX). An existing one is
  tightened when the server starts.
- Security: notices and user actions kept in the run summary are redacted like events.
- Security: scenario names and step labels with line breaks can no longer become code in the exported pytest file.

### Fixed
- A WordPress plugin or theme tested on a site that runs from another compose project is no longer taken for
  "another project's container". An address the user set is never replaced by an AI answer, and an address AI
  names is stored only when something answers there.
- `test_website(paths=[...])` on pages that send a signed-out visitor to the sign-in page: those pages are reported
  as not tested (`requested_not_tested`, a `NOT TESTED:` line) and the run ends `incomplete`. It ended `passed` on
  the strength of the sign-in page.
- A sign-in role with `via: wp-cli` works without `preset: wordpress`, and when its cookies cannot be made the run
  says why. It said "no environment variables are named" for a role that needs none.
- `api_access` counts a plugin's sibling REST namespaces (`myplugin/v1/admin`) as its own, and says "all N REST
  routes are public" when the project file lists them all, not "no REST routes were found".
- A failed scenario no longer reads as an audit failure: the headline says `scenarios failed; audit passed`, and
  the audit verdict counts only what audits and the monitor found in the project's own code.
- `fuzz_forms` puts the run back on the page it started on; a link click that lands on another page than the one
  asked for is followed by opening that page by its address.
- `validate_scenarios` refuses unknown keys on steps that take a target and a value. `expect_count: {count: 0}` was
  accepted and crashed the run; the message now says to use `value`.
- A scenario that ends on a `request` with `expect_status` or `expect_json` is no longer called incomplete.
- A slow REST route of another plugin (WooCommerce's cart on a site where one plugin is under test) is filed as the
  site's issue, outside pass/fail, not as the project's own.
- `expect_text`, `expect_no_text` and `wait_until` do not count words that are only inside a text field, a textarea
  or a message box being typed in; the failure names `expect_value`.
- `test_website` with `changed_files` and `only_changed=true` tests only the changed pages. It ran the whole plan,
  because the plan LeanQA wrote itself counted as the caller's own scenarios.
- The agent instructions name the `incomplete` outcome, the `look` request kind and the `view_images` capability;
  the tool table in `docs/agents.md` lists every tool with its real arguments; `set_project_context` says that
  the test account's password is stored with the project.
- A run whose `url` had a path could end `passed` without opening that page (a goal that named forms only to rule
  them out planned the forms pack, which mapped the site from `/`). The requested page is now the page the run
  opens first, pre-flight and sign-in discovery look at it instead of the front page, the run returns to it after a
  skipped or declined sign-in, and a run that never opened it ends `incomplete` (`NOT OPENED:` in the report).
- A public page of an app whose front page redirects to its sign-in page was treated as private, so a public-only
  run was asked for an account.
- Goal phrases written with a hyphen ("sign-in", "log-in") were not recognised.
- `expect_url` judged the address while a client-side redirect was still in flight, and blamed the app for an
  address it redirects by design; the failure now names the redirect and counts as a scenario problem.
- A declined permission was announced again on later steps of the same run, and the same question could be asked
  twice; the first answer now holds for the run.
- The keyboard, slow-network and navigation checks LeanQA adds beside given scenarios opened their pages without
  the status those scenarios expect, so a page declared `goto: {path: /old, expect_status: 410}` failed on its
  410. The added visit now expects the same status.
- "Same build as the previous run" after a rebuild: the assets fingerprint now hashes the bundler's manifest
  (`public/build/manifest.json` and its kin, from the serving folder or the site), which names every chunk, and a
  new bundle on the same commit is another build.
- A field on a wizard step that is not open yet failed with "not drawn (0x0)". It now names the step and the
  click that opens it (`- click: {role: button, name: "Next"}`), and counts as a scenario problem.
- Text checks in journeys a model planned guessed the app's wording ("Chicken Kebab x40" where it writes
  "40 × Chicken Kebab"). Such a check now passes on the same words and numbers in another order or format (said
  in its note); with nothing like it on the page it fails as an "unverified expectation", a scenario problem. A
  check you wrote is never loosened; its failure names the near match.
- The `scenarios` example in the tool schema used `fill: {label: ...}`, which the validator refuses. A target key
  written next to `value` now says to move it into `target`; an unknown target key `url` points at `expect_url`.
- A scenario that typed its password through a label or text target was not seen as signing in, so the report
  said LeanQA did not sign in.
- "the page has no form" on a page whose form opens in a dialog: a tested dialog form counts as the page's form,
  and one left alone says why and which control opens it.
- A closed cart drawer (moved off-screen, or hidden from assistive technology) was reported as a dialog open on
  load, and later failures were blamed on it.
- A captcha met in the middle of a run: the scenarios that need that sign-in are not tested (skipped with the
  reason), instead of failing on the sign-in page.
- A field the app renamed (its placeholder changed) is found again in a later scenario of the same run.
- A control renamed in the app ("Chat with us" to "Open chat") is found by the one word it still shares, when it
  is the only control of its role that does.
- `wait_until` with `text` did not see text inside an open shadow root, and `expect_no_text` passed on it.
- `audits: {api_access: true}` in a run's settings dropped the file's public list, owner and methods.
- `forms.hosts: [localhost]` did not allow form submits on 127.0.0.1.
- A `POST .../v1/session` of a REST namespace (a visitor starting a chat) was counted as a sign-in.
- `GET /mcp` answered 406; it now answers 405 (POST only), as the MCP specification says.
- `wait_until` cut its note at the first " to " of the waited text.
- `leanqa run <url with a path>` did not find the project stored at that address's origin.
- A click waited up to half a second after every click for a navigation that never came.
- A click whose navigation had started but not arrived did not wait for the new page.
- The limit on parallel runs holds after a settings change.
- `adjust_load`'s `extend_s` can no longer take a load test past `LEANQA_LOAD_MAX_DURATION_S`; the answer says
  what was granted.
- A boolean setting sent as text ("false", "0", "no", "off") is stored as false; an unclear value is refused.
- A scenario cut short by a closed window and then cancelled is no longer counted in the summary.
- A refused API endpoint seen after the "API does not accept the session cookie" issue was stored is added to
  that issue.
- Commands that time out (shared-site commands, a role's cookie command, `app.version_command`, agent-client
  registration) are stopped together with the processes they started.
- Deleting a project deletes its AI usage rows.
- `LEANQA_HOME=~/.leanqa` and `LEANQA_PROJECTS_ROOT` expand `~`.
- Panel: runs and scenarios with status `incomplete` have a label, colour and filter; issue kinds `api`, `load`,
  `environment` and `state` can be filtered; a run page no longer shows the previous run's progress or a late
  answer from another run; an answered question disappears at once.
- Two runs of one server against one shared site (`shared: {lock: local}`): the run that waits now always says in
  its log which run it waits for (on Python 3.11 it could wait without a word).
- Forms behind an announced rate limit: a double-click check counts as two requests, and a request whose answer
  the browser dropped is still counted, so the limit is not hit by the check itself.
- `GET /api/issues?origin=...&limit=N` returned fewer than N issues (or none) when more of that origin existed; the
  limit now applies after the origin filter.
- Deleting a run also deletes its AI usage rows.
- `PUT /api/settings` with one refused value no longer stores the values that came before it in the same call.
- `request` steps: a `save:` or `expect_json` path with a part that cannot be read (`$.items[-1]`, `$foo`) is an
  error instead of silently giving the whole document; `expect_json: {active: true}` no longer passes on `1` (and
  `false` on `0`); a scenario's own `Content-Type` header replaces the default instead of being sent beside it.
- The crawler no longer skips pages whose address merely contains "log-out" or "sign-out" inside a longer word
  group (an article like `/blog/how-to-log-out-of-your-account`); real sign-out links are still skipped.
- The source outline no longer fails when a listed file was deleted meanwhile; that file is left out.
- A remembered model answer is not reused for a question that asks for a stricter format than the answer has.
- The run page no longer carries a pending or failed cancel/pause/resume from one run to the next.

### Security
- With `LEANQA_PROJECTS_ROOT` set, a project folder outside that root is refused by the API, the CLI and the agent
  tools, not only hidden in the folder picker.
- The companion extension's content script checks the sender's window and origin and the shape of a test-bar
  message before using it.

## [0.2.0] - 2026-12-18

### Added
- Scenario key `signed_in: false`: the scenario starts signed out, and the run's session comes back after it.
- Two-step verification with an authenticator app: `LEANQA_SIGNIN_TOTP_SECRET`, a role's `totp_env` in
  `leanqa.yml`, or `${totp:NAME}` in a scenario make the current code.
- `get_run_summary` lists `app_defects` apart from `scenario_problems`. Each failure has a `cause`
  (`app | scenario | unclear`) and, when there is one, the element's box and computed style.
- `answer_request` takes a `SIGNIN` request id (JSON answer), and `answer_signin` takes a `test_account`
  request id.

### Changed
- A project is bound by its folder first. A URL registered for another folder no longer captures it, so a
  run reports the build of the folder it was given.
- An account the coding agent gives is used as a pair and kept for the project once it signs in.
- `fill`, `select`, `check` and `uncheck` act only on a field, a select list or a checkbox/radio. A link
  or a text that mentions the label never stands in for one.
- A failed scenario step caused by how the scenario is written is reported at medium severity, not high.
- The wait hint includes the usual start-up and wrap-up time of the project's earlier runs.

### Fixed
- Text below the fold inside a scrolling area of an app shell was reported as hidden.
- A failure quoted a hidden "Loading" heading, and a promotional banner as the page's status message.
- Opening the sign-in page while already signed in failed with a browser stack trace. It now says the
  app redirected because a session was alive.

## [0.1.0]

First public version.

[Unreleased]: https://github.com/faridmasoum/leanqa/compare/v0.3.0...HEAD
[0.3.0]: https://github.com/faridmasoum/leanqa/compare/v0.2.0...v0.3.0
[0.2.0]: https://github.com/faridmasoum/leanqa/compare/v0.1.0...v0.2.0
[0.1.0]: https://github.com/faridmasoum/leanqa/releases/tag/v0.1.0
