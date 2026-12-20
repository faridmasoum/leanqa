# Changelog

All notable changes to LeanQA are listed here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and versions follow
[Semantic Versioning](https://semver.org/). Before 1.0, a minor version can change behaviour.

The agent protocol (MCP) has its own version, shown by `connect` and `/api/meta`. It is still `1`: every
change below only adds to it.

## [Unreleased]

### Added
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

### Changed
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

### Fixed
- `wait_until` with `text` did not see text inside an open shadow root, and `expect_no_text` passed on it.
- `audits: {api_access: true}` in a run's settings dropped the file's public list, owner and methods.
- `forms.hosts: [localhost]` did not allow form submits on 127.0.0.1.
- A `POST .../v1/session` of a REST namespace (a visitor starting a chat) was counted as a sign-in.
- `GET /mcp` answered 406; it now answers 405 (POST only), as the MCP specification says.
- `wait_until` cut its note at the first " to " of the waited text.
- `leanqa run <url with a path>` did not find the project stored at that address's origin.
- A click waited up to half a second after every click for a navigation that never came.
- A click whose navigation had started but not arrived did not wait for the new page.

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

[Unreleased]: https://github.com/faridmasoum/leanqa/compare/v0.2.0...HEAD
[0.2.0]: https://github.com/faridmasoum/leanqa/compare/v0.1.0...v0.2.0
[0.1.0]: https://github.com/faridmasoum/leanqa/releases/tag/v0.1.0
