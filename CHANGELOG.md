# Changelog

All notable changes to LeanQA are listed here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and versions follow
[Semantic Versioning](https://semver.org/). Before 1.0, a minor version can change behaviour.

The agent protocol (MCP) has its own version, shown by `connect` and `/api/meta`. It is still `1`: every
change below only adds to it.

## [Unreleased]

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
