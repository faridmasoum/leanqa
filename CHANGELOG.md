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
- Each run's report names the `leanqa.yml` it read; `connect` shows it and its key settings.

### Fixed
- `wait_until` with `text` did not see text inside an open shadow root, and `expect_no_text` passed on it.
- `audits: {api_access: true}` in a run's settings dropped the file's public list, owner and methods.
- `forms.hosts: [localhost]` did not allow form submits on 127.0.0.1.
- A `POST .../v1/session` of a REST namespace (a visitor starting a chat) was counted as a sign-in.
- `GET /mcp` answered 406; it now answers 405 (POST only), as the MCP specification says.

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
