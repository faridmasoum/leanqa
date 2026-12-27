# Project file: `leanqa.yml`

A `leanqa.yml` in the project's root tells LeanQA everything it would otherwise ask a person: how to
start the app, whether it may submit forms, which test accounts to use, which hosts the browser may
reach, and what the report should leave out. With it, one `run_project` call (or `leanqa run`) starts
the app, tests it, stops it and returns a finished result, without waiting for anyone.

LeanQA also reads `leanqa.yaml` and `.leanqa.yml`. Every key is optional. The same keys can be passed
as `settings` to the MCP tools `run_project` and `test_website`, or with `leanqa run --settings`; those
win over the file. A project without a file and without `settings` behaves as before.

`leanqa init <folder>` writes a starting file from what the analyzer found (stack, start command,
seeded accounts). Agents get the format with the MCP tool `get_project_file_format`.

## Full example

```yaml
version: 1
unattended: true            # never wait for a person: anything not declared gets the safe answer (no, skip)
testid_attribute: data-test  # where the app writes test ids ({testid: x} targets); unset: data-testid, then
                            # data-test, data-cy, data-qa and data-test-id are all tried
app:                        # LeanQA starts the app itself, on a throwaway database, and stops it afterwards
  manage: true              # may LeanQA run the commands below
  database: disposable      # required for `setup`: LeanQA never runs setup against a database you keep
  port: auto                # a free port; {port}, {tmp} (a temporary folder) and {project} fill in below
  env: {DB_CONNECTION: sqlite, DB_DATABASE: "{tmp}/app.sqlite", MAIL_MAILER: log}
  setup: ["php -r \"touch('{tmp}/app.sqlite');\"", "php artisan migrate --force --seed"]
  start: "php artisan serve --host=127.0.0.1 --port={port}"
  ready_url: "http://127.0.0.1:{port}/"   # must answer before testing starts
  teardown: []              # the server is stopped and {tmp} deleted anyway
  timeout_s: 120
  version_url: /api/version # the build under test, recorded with every run and shown in the report (a version or
                            # commit; JSON fields version/commit/build are read). Else version_command's output,
                            # else the project folder's git commit, else a hash of the start page's assets.
  version_command: "git describe --tags --always"
forms:
  submit: true              # submit empty, invalid and hostile values into forms
  hosts: [localhost, 127.0.0.1]   # only when the app runs on one of these hosts
  protect: true             # default: forms that edit identifiers (slug, domain, handle, API keys, current
                            # password) or sit on settings/profile/account pages are never submitted, so a run
                            # cannot change what the next runs depend on. false: test them (throwaway data only)
  protect_fields: [store_code]     # more field names or labels to protect (regexes)
  protect_paths: [/team/settings]  # more page paths to protect (regexes)
signin:
  on_missing: skip          # a sign-in screen with no declared account: skip | ask
  repeat: crawl             # scenarios without a role run again per role: crawl (crawls only) | all
  logout_url: /logout       # opened before switching roles (cookies, storage and the tab are reset anyway)
  roles:
    admin: {identifier_env: QA_ADMIN_USER, password_env: QA_ADMIN_PASSWORD, login_url: /login, check_url: /admin,
            identity_url: /api/user}   # must name this role's account, or the role fails
network:
  block_external: true      # the browser sends nothing outside the app's host and `allow`
  allow: ["*.example-cdn.com"]
  expected:                 # answers the app gives on purpose: never reported as failed requests
    - {path: /api/cart, status: 404}   # "no cart yet": the app answers 404 until something is added
    - {path: /api/orders/*/status, method: PATCH, status: 409}
routes:
  include: [/reports]       # always tested, even when nothing links there
  exclude: [/logout, /admin/danger]
  values: {id: 1}           # a value for every route parameter with this name
  params: {"/invoices/:kind/:id": [{kind: sale, id: 1}]}
  params_file: storage/leanqa-params.json   # written by setup (same shape as params)
report:
  min_severity: medium      # lower findings stay out of the default answer
  fail_on: high             # `leanqa run --fail-on` default
```

## What a run records

- **The build under test** (`app.version_url`, `app.version_command`, the project's git commit, or a hash of the
  start page's assets): in the first lines of every report, so results can be tied to a build. A run on the same
  build as the previous one says so.
- **Who each role was**: after signing in, the role's account must be the one named by `identity_url` (or found
  in a current-user answer such as `/api/user`). A role signed in as someone else fails, and so does the run.
- **Every write**: each POST, PUT, PATCH and DELETE the run sent to the app, with its status, role, scenario and
  the action that sent it (`summary.writes`, and "Writes this run made" in the HTML report).
- **Steps not reached**: after a failed step, and for every scenario of a role that could not sign in; a run
  never passes on steps it skipped.

## Running without a person

`unattended: true` means no run ever stops in `needs_user` or `needs_agent`. Everything the file
declares is used as the answer; anything it does not declare gets the safe answer (do not start the
app, do not submit forms, skip the sign-in) and is listed once as a note in the report, so you know
what to add.

Without `unattended`, LeanQA collects every undeclared decision before the browser opens and asks them
together in one `PERMISSION` (kind `run_setup`). An agent answers all of them with one call:
`answer_run_setup(run_id, start_app, submit_forms, signin)`. Nothing else is asked during the run.

## Test accounts and roles

Each role names environment variables, never values. A file that contains a value under a role
(`password:`, `identifier:`, ...) is refused with a message saying which `_env` key to use.

| Key | Meaning |
|---|---|
| `identifier_env` | Variable holding the email or user name. |
| `password_env` | Variable holding the password. |
| `otp_env` | Variable holding a fixed one-time code, if the app asks for one. |
| `totp_env` | Variable holding an authenticator (TOTP) secret: the base32 text an authenticator app takes, or an `otpauth://` link. A fresh code is made at every sign-in that asks for one; it is never stored. |
| `extra_env` | Other fields: `{field label or name: VARIABLE}`. |
| `login_url` | Sign-in page, for example `/login` or `/wp-login.php`. |
| `check_url` | A page only this role can open; used to confirm the sign-in worked. |
| `cookie_command` | A command printing the role's session cookies: signs in without a password. `{user}` is `cookie_user`. |
| `via` | `wp-cli`: the built-in WordPress cookie recipe for `cookie_user` (through `commands.wp`). It implies WordPress's `login_url` and `check_url`, so `preset: wordpress` is not needed for it. |
| `cookie_user` | The account's login name (not a secret) a cookie command signs in as. |

Where the values come from, first match wins:

1. the run's `secrets` (`run_project(..., secrets={"QA_ADMIN_PASSWORD": "..."})`, or
   `leanqa run --secret NAME=value`): kept in memory for that run only, never in the database;
2. `signin.env_file: .leanqa.env`, a file of `NAME=value` lines next to `leanqa.yml`, read when a run
   starts (keep it out of version control);
3. the environment.

Scenarios use the same names: `fill: {target: {label: Password}, value: "${QA_ADMIN_PASSWORD}"}`.
`signin.preset: wordpress` fills `login_url` (`/wp-login.php`), `check_url` (`/wp-admin/profile.php`) and
the form's fields for every role.

How a run uses roles:

- Every scenario first runs signed out. Then each role signs in once and its session is kept for that
  role's scenarios. Sessions never leak from one role to the next.
- A scenario with `role: admin` runs only as that role. Scenarios without a role are repeated per role:
  the crawl only (`repeat: crawl`, the default) or all of them (`repeat: all`).
- An issue found by several roles is reported once; `details.roles` lists them.
- A missing variable, or a sign-in that fails, is reported once and that role's scenarios are skipped.
  Nobody is asked.
- A value read from a variable is masked as `***` in the events, the logs and the report, and it is not
  written to the database. A run's `secrets` are kept in memory for that run only.
- Two kinds of value are stored in the database: a test account given to LeanQA by a coding agent (through
  `set_project_context` or a sign-in answer), kept in the project's sign-in settings so later runs sign in
  without asking (see [protocol.md](protocol.md)); and model API keys saved in the panel, kept in the models
  table and shown masked.
- The data folder (`LEANQA_HOME`) holds the database, screenshots and browser sessions. It is private to its
  owner: the folder is created with mode 0700 and the database with 0600 (POSIX).

### Signing in without a password

`cookie_command` (any stack) or `via: wp-cli` with `cookie_user` (WordPress) gives a role its session cookies
without a password; see [scenarios.md](scenarios.md#without-a-password). `commands.wp` says how wp-cli runs for
this site (`wp`, `ssh host wp --path=...`, `docker exec -i box wp`); the PHP reaches it on stdin.

## One site, several testers: `shared`

```yaml
commands: {allow: true}
shared:
  lock: wp-option           # off | local | wp-option | command (with acquire / release)
  wait_s: 600
  snapshot: true
  options: [chatomatic_*]
  tables: [chat_messages]
  restore: rows             # report | options | rows
```

- `lock: local`: runs of this LeanQA server against the same address take turns. `wp-option`: also across
  machines, through an option `leanqa_lock` in the site's database (taken with wp-cli; refreshed while held;
  stale after `ttl_s`). `command`: your `acquire` and `release` commands (exit 0 = done; `LEANQA_RUN_ID` and
  `LEANQA_HOLDER` are set). A run that waited `wait_s` without the lock ends `incomplete` with "Shared site: NOT
  STARTED": nothing was tested, and it is not an app defect.
- `snapshot: true`: before the first scenario and after the last, the options matching `options` and, per table
  (all, or `tables`), the row count and the largest primary key. The report's "Site state" line and
  `summary.site_state` list the options the run changed and the rows it added, also in third-party plugin tables
  that no browser request shows. Without wp-cli, `snapshot_command` prints `{"options": {...}, "tables": {name:
  {rows, key, max_id}}}`.
- `restore: options` puts changed options back; `restore: rows` also deletes the rows added to the tables listed
  in `tables`. Only after a run that held a `wp-option` or `command` lock the whole time, so another tester's
  rows are never touched. The record is kept in the run's folder (`site-state.json`); `leanqa restore RUN`
  finishes a restore a stopped run did not.

All of these commands run under `commands.allow` (asked once otherwise; an unattended run does not run them).

## Starting the app

With `app.manage: true` and a `start` command, LeanQA:

1. picks a free port (`port: auto`) and makes a temporary folder; `{port}`, `{tmp}` and `{project}`
   are filled into `env`, `setup`, `start`, `ready_url` and `teardown`;
2. runs each `setup` command in the project folder, only if `database: disposable` is declared;
3. starts `start` and waits until `ready_url` answers with a status below 400 (up to `timeout_s`);
4. tests, then runs `teardown`, stops the server and deletes the temporary folder, also when a step
   failed half-way.

A command that fails ends the run with the command, its exit code and the last 20 lines of its output.

The analyzer checks a proposed start command before suggesting it: `docker compose config` (catches a
variable that is not set), a missing program, missing `vendor/` or `node_modules/`, a missing `.env`
or an empty `APP_KEY`. For Laravel it also suggests a SQLite recipe that needs no Docker and no
database server.

## Network

With `network.block_external: true` (the default for any project with a file or `settings`, so also
for an unattended run without a file), the test browser sends nothing to a host other than the app's
own and the hosts in `allow` (`*.domain.com` wildcards work). Blocked requests are counted by host; they
are not reported as broken resources. When no error followed them the report gives one short line (the hosts
are in `summary.blocked` and the JSON's `blocked_hosts`). When a script or request was blocked on a page that
then threw an uncaught exception, the issue says "Possibly caused by the blocked request to ...", and the
report names those hosts with how to allow them (`settings={"network": {"allow": ["fonts.bunny.net"]}}` on
the call, or `network.allow` here). A blocked font or
stylesheet never stops a run: a page counts as empty only when it still shows nothing after 10
seconds, and a run stops before testing only when that empty start page's scripts were blocked. Forms
whose action points at another host are not submitted.

`network.expected` lists answers the app gives on purpose, such as a 404 that means "nothing pending":
`path` (with `*` for any part), `status` (one or a list) and optionally `method`. Those answers are never
reported as failed requests. Without it, a GET that answers 404 with a JSON body is reported as a `low`
"API answers 404 with JSON" note, not as a failed request. A refused change (a 4xx to a request that
is not GET) is not reported when the same request is sent again and succeeds, as in a
confirm-then-retry flow, or when a later `expect_text` / `expect_visible` in the scenario passes.

LeanQA sees only the browser. Mail, SMS, payments and queues sent by the server are the project's job:
point them at local drivers in `app.env` (`MAIL_MAILER=log`, `QUEUE_CONNECTION=sync`, test payment
keys).

## Routes

- `include`: paths always tested, even when nothing links there (admin pages, hidden pages).
- `exclude`: paths never opened (`/logout`, destructive pages). Glob patterns work: `/admin/*/delete`.
- Routes with parameters (`/invoices/{kind}/{id}`, `/users/:id`) are tested with the values from
  `params`, `params_file` (JSON written by `setup`, same shape) or `values` (one value per parameter
  name). A route with no value is listed as untested with the reason `needs_params`.

Every route that was not tested gets a reason: `needs_signin`, `needs another role`, `needs_params`,
`excluded`, `page_limit`, `not_reached`, `error: HTTP 500`. The report gives the count; the MCP tool
`list_untested(run_id)` gives the list.

## Report and baseline

- Issues are grouped by rule: one line for "Image without alt text" with its pages, not one line per
  page.
- After a run, `accept_baseline(run_id)` (or `leanqa baseline accept <folder> [--run RUN_ID]`) records its issues as
  known. Later reports show only what is new, plus how many were fixed and how many are still open.
  Before any baseline is accepted, a run is compared with the previous finished run of the same
  project and paths, so `fixed` counts from the second run on. Issue ids (`#7e532486a882`) are derived
  from what the issue is and where, so the same problem keeps its id from run to run.
  A run with nothing new answers in a few lines.
- `report.min_severity` keeps lower findings out of the default answer; `list_issues` still shows them.

## Speed budgets

```yaml
budgets:                # every key is optional
  lcp_ms: 2500
  fcp_ms: 1800
  inp_ms: 200           # judged only on a page where something was clicked or typed
  tbt_ms: 300
  cls: 0.1
  ttfb_ms: 800
  transfer_kb: 1500
  requests: 80
  js_kb: 400            # bytes of script on the wire, from the run's request log (capture_network not off)
  paths:                # other limits for pages whose path matches a glob
    "/checkout*": {lcp_ms: 3000}
```

A value over its budget is a medium `perf` issue ("Over the LCP budget", "Over the page weight budget", ...) that
names the value, the budget and where the budget comes from. A budget replaces LeanQA's own threshold for that
metric on that page. Timings are measured again and are `info` on a busy machine or a development server, as the
built-in ones are. An unknown key under `budgets` (or under a `paths` entry) is refused with the list of valid keys.
See [checks](checks.md#budgets).

## Testing only what changed

`run_project(..., changed_files=[...])` or `leanqa run --changed a.php b.vue` / `--since main` maps
the files to routes (route files, Laravel controllers, Blade views, Inertia pages) and tests those
first; `only_changed` tests only them. A changed file that maps to no route (a layout, CSS, a config)
makes the run complete and the report says why. Tests, docs and migrations are ignored.

## Exit code for CI

`leanqa run <folder> --fail-on high` exits 1 when the run found a new issue of that severity or worse
(new compared with the baseline, if there is one), 2 when the app could not start, and 0 otherwise.
Without `--fail-on`, the exit codes are as before.

## WordPress

A plugin (`Plugin Name:` header) or theme (`Theme Name:` in `style.css`) is recognised. LeanQA then
never proposes `npm start`, turns `add_menu_page` / `add_submenu_page` / `add_options_page` into admin
pages (`/wp-admin/admin.php?page=<slug>`, sign-in required), lists `register_rest_route` under
`/wp-json/` as API routes (never opened as pages), and notes the plugin's shortcodes.

The code shows only calls written out literally. With the site's address, LeanQA also reads the live REST
index (`/wp-json/`, or `/?rest_route=/`), which lists every route with its methods and required arguments,
including routes registered in loops; and during a run, after each role signs in, the admin menu
(`#adminmenu`) adds the plugin's screens the code did not show. Every answer says which source it used; when only
the code was available it says that routes registered in loops may be missing.
`get_project_file_format(project_path, base_url)` and `leanqa init` suggest a file like this:

```yaml
# no app: section: LeanQA tests a running WordPress (wp-env, Docker, Local), base_url points to it
signin:
  preset: wordpress
  env_file: .leanqa.env               # QA_ADMIN_USER=..., QA_ADMIN_PASSWORD=...
  roles:
    admin: {identifier_env: QA_ADMIN_USER, password_env: QA_ADMIN_PASSWORD}
routes:
  include: ["/wp-admin/admin.php?page=my-plugin", "/wp-admin/admin.php?page=my-plugin-settings"]
  exclude: ["/wp-login.php?action=logout"]
scope:
  scripts: ["/wp-content/plugins/my-plugin/"]  # other plugins' errors: grouped apart, not counted
  selectors: ["#my-plugin-root"]               # other plugins' and the theme's elements: not counted
audits:
  api_access: {methods: read, owner: admin, public: []}
```

### REST access matrix (`api_access`)

At the end of a run, every REST route of the plugin is called over HTTP (no browser) as each identity below its
owner: signed out, every other declared role with its own session and nonce, and the owner's session without a
nonce and with a wrong one. An answer other than 401 or 403 is an issue, one per route, with the whole matrix in it
(high when a signed-out caller or a missing nonce gets through, medium when only a lower role does). A 400 is often
a missing argument checked before the rights: the call is repeated once with dummy values. 404, 405 and a 400 that
stays are not counted.

| Key | Default | Meaning |
|---|---|---|
| `methods` | `read` | `read`: GET only. `all`: also POST, PUT, PATCH and DELETE, sent without valid rights. A route that is wrongly open may then change data, so use it only on a throwaway site. |
| `owner` | first role | the role every route belongs to |
| `public` | `[]` | routes meant to be open (same patterns as `routes`) |

It runs by default for WordPress projects (`audits: {api_access: false}` turns it off) and for any project when
`checks` names `api_access`. Declare a lower role (for example `subscriber`) under `signin.roles` to test it too.

### Captchas

A captcha on the sign-in screen (reCAPTCHA, hCaptcha, Cloudflare Turnstile, Jetpack Protect's math question, "prove
you are human") is reported as "sign-in blocked by a captcha"; LeanQA does not try to sign in, and that role's
scenarios are skipped with that reason. Turn the captcha off on the test site, or allow the test machine.

A throwaway WordPress database is prepared by your own `setup` commands (for example
`wp db reset --yes` and `wp core install` with WP-CLI).

## Links, scope and the result

- `routes.exclude` patterns may include parameters: `/wp-login.php?action=logout` matches that path
  whenever `action=logout` is among its parameters. They apply to the crawler, the link checker and
  load tests.
- `audits: {links: false}` turns the link checker off; `audits: {links: {exclude: [...]}}` skips some.
  Links are checked without the session's cookies, and a link that signs out, deletes or carries a
  nonce / CSRF token is never requested.
- `scope: {scripts: [...]}`: errors from scripts that match none of the patterns are third-party:
  grouped by source, shown with `list_issues(origin='third_party')`, and left out of the pass/fail result.
  Without it, scripts from other hosts are third-party, and so is an exception thrown by a script in a
  WordPress plugin or theme folder (`/wp-content/plugins/<name>/`) after LeanQA blocked a request on that page
  (a tracking pixel whose real script was blocked). A plugin-folder script that throws with nothing blocked is
  reported as the project's own but does not stop the scenario, since LeanQA cannot tell whose plugin it is;
  declare `scope.scripts` to decide. Inline code that throws after a block is treated the same way.
- `scope: {selectors: [...]}`: what the project draws. An accessibility, layout, image, link or
  interaction finding is the project's own only when its element is inside one of them; one issue per
  rule then holds the elements outside, as third-party.
- With any scope declared, findings about the site as a whole (security headers, cookies, SEO, speed)
  have origin `site`.
- Every issue in every export (JSON, JUnit, HTML, `/api/issues`, `leanqa run --json`) carries
  `origin` (`own`, `third_party` or `site`) and `third_party: true|false`. Only `own` issues count for
  pass/fail and `fail_on`; the JSON report keeps the rest under `other_issues`, the HTML report in a
  "Not the project's" section.
- A same-site download link on a signed-in page (an export with a nonce, for example) is checked with
  the session, and the issue names the identity used. A link whose address is HTML-escaped twice
  (`&amp;amp;` in the page, so the parameter arrives as `amp;_wpnonce`) is its own issue and is never
  requested.

## Load tests

```yaml
load:
  allow_hosts: [staging.example.com]  # besides this machine and private networks
  profiles:
    checkout-peak: {kind: stress, users: 150, paths: [/, /shop, /cart], thresholds: {p95_ms: 800}}
```

`start_load_test(project_id, profile="checkout-peak")` or `leanqa load <folder> --profile checkout-peak`.
The full format: `get_load_test_format()`.

## Who decides side effects

A value declared here (`forms.submit`, `app.manage`, `commands.allow`) always wins. `commands: {allow:
true}` lets scenarios run `command:` steps (see the scenario docs); `false` refuses them. `approve_side_effects=true` (or
`leanqa run --yes`) answers only what this file leaves open. An unattended run answers the rest with
“no”. `submit_forms` is the name of the form question in `answer_run_setup`.
