# Scenarios

A scenario is a small YAML file that describes one user journey. LeanQA runs it in a real Chromium,
and every page the journey reaches is audited automatically (console errors, failed requests,
accessibility, layout, images, links, SEO, security headers, text problems), so a scenario only
has to describe the flow and what should be true at the end.

```yaml
name: Sign in
steps:
  - goto: /login
  - fill: {target: {label: Username}, value: demo}
  - fill: {target: {label: Password}, value: demo123}
  - click: {role: button, name: Sign in}
  - expect_url: /dashboard
  - expect_text: Welcome back
```

Where scenarios come from:

| Source | How |
|---|---|
| `project-test` | Translated from your existing Playwright, Cypress, Selenium or WebdriverIO tests when you add a folder. |
| `smart` | LeanQA's built-in checks (crawl, forms, keyboard, ...). |
| `manual` | Written or edited by you in the panel, or recorded with the companion extension. |
| `agent` | Sent by a coding agent (MCP `add_scenario` or `test_website`). |
| `ai` | Suggested by a text model from a goal in words (only if you configured one). |

You can check a scenario without running it: `POST /api/scenarios/validate` with `{"yaml": "..."}`
returns the parsed steps or a readable error such as `step 1: unknown action 'jump'`.

## Document structure

| Key | Required | Meaning |
|---|---|---|
| `name` | yes | Shown in the panel and reports. |
| `steps` | yes | A non-empty list. Each step is a mapping with a single action key. |
| `viewport` | no | `desktop` (1366×800, default), `tablet` (820×1180) or `mobile` (390×844). |
| `tags` | no | A list of words, for your own grouping. |
| `description` | no | Free text. |
| `setup` | no | Steps run before `steps` (shown as `setup: ...`). |
| `teardown` | no | Steps run after `steps`, also when a step failed: put back what `setup` changed. |
| `variables` | no | `${name}` values from the start: `variables: {mode: dark}`. |
| `each` | no | A table: the scenario runs once per row, named `Name [key=value]`, with the row's values as `${name}`. |
| `fresh` | no | `true`: start in a new tab with the storage of every site the run opened cleared (cookies, localStorage, sessionStorage). A signed-in run keeps only its sign-in. For a chat or wizard that remembers where the visitor left off. |

A misspelt key (`setps`, `teardwon`) is refused with a suggestion; other extra keys are ignored.

Every run starts clean: before the first scenario and after each one, LeanQA clears the site's cookies and
storage, sessionStorage included. A signed-in run puts back only the keys it had right after signing in, not
the ones a scenario wrote. Other origins the run opened (a widget's host, the app's other address) are not
cleared between scenarios: when a scenario's first check fails and such keys were there when it started, the
failure names them. `fresh: true` clears every origin for that scenario.

A step can also carry a `note:` key (free text), and can be written in a long form:
`{action: click, target: {text: Save}}`.

## Targets

Most actions need a TARGET: how to find the element. Prefer the semantic keys; they survive
redesigns better than CSS.

| Key | Finds | Example |
|---|---|---|
| `role` + `name` | An element by its accessible role and name. While a modal dialog is open (`aria-modal="true"`, a modal `<dialog>`, or a `role="dialog"` over a backdrop that covers the window), it is looked up in the dialog first. When a click or another action finds several elements with different names (`Save` matches "Save draft" and "Save and publish"), the one named exactly is used, else the step fails with the candidates listed (add `exact: true` or `nth`). The same control repeated, such as a Remove button on every row, uses the first. A check (`expect_visible`) is satisfied by any match. | `{role: button, name: Sign in}` |
| `label` | A form field by its label | `{label: Email}` |
| `placeholder` | A field by its placeholder | `{placeholder: Search}` |
| `text` | An element by its visible text | `{text: Add to cart}` |
| `testid` | `data-testid`, then `data-test`, `data-cy`, `data-qa`, `data-test-id` (`testid_attribute` in leanqa.yml or the project settings goes first) | `{testid: checkout}` |
| `alt` | An image by its alt text | `{alt: Company logo}` |
| `title` | An element by its `title` attribute | `{title: Close}` |
| `css` | A CSS selector | `{css: "#submit"}` |
| `xpath` | An XPath expression | `{xpath: "//button[1]"}` |

Modifiers: `exact: true` (whole-string match instead of "contains", case-insensitive by default) and
`nth: 2` (the third match, counting from 0). A plain string also works as a target: `click: Save`
means visible text "Save"; strings that look like CSS (`#id`, `.class`, `[attr]`) are treated as CSS,
`//...` or `xpath=...` as XPath, and `css=`/`text=` prefixes are honoured.

When several elements match, the first visible one is used.

## Actions

Paths are relative to the project URL. Every action below comes from the scenario model in
`src/leanqa/scenarios/model.py`.

### Navigation

| Step | Meaning |
|---|---|
| `goto: /path` | Open a page. Fails if the page answers with HTTP 400 or higher. A full URL also works. The query string and `#hash` are kept exactly. A load that times out, or a gateway's error page (502, 503, 504, Cloudflare's 520-530), is tried once more after 2 s; a second failure is reported with the cause **environment** (a tunnel or proxy), not as an app defect. |
| `goto: {path: /admin/settings, expect_status: 403}` | Open a page that must refuse: it passes only on that status (or one of a list, `[401, 403]`). The expected 4xx is not reported as an error and the page is not audited. Keyboard and slow-network passes LeanQA adds on the same page expect the same status. |
| `back` / `forward` / `reload` | Browser history buttons. |
| `viewport: mobile` | Switch to `desktop`, `tablet` or `mobile` in the middle of a journey (the page is audited again at the new size). |

### Actions on elements

| Step | Meaning |
|---|---|
| `click: TARGET` | Click. When the click opens another page, LeanQA waits for it up to the navigation timeout (30 s), not the step timeout, so a slow sign-in POST does not fail the step; the note says how long it took. |
| `dblclick: TARGET` | Double-click. |
| `hover: TARGET` | Move the mouse over it. |
| `check: TARGET` / `uncheck: TARGET` | Tick or untick a checkbox or radio. |
| `fill: {target: TARGET, value: "text"}` | Replace the field's content. |
| `select: {target: TARGET, value: "Option"}` | Pick an option by its label (falls back to its value). |
| `upload: {target: TARGET, value: path/to/file}` | Set a file input. Relative paths are relative to the project folder. |
| `press: Enter` | Press a key (Playwright key names: `Enter`, `Tab`, `Escape`, `Control+A`, ...). |
| `wait: 500` | Wait this many milliseconds, 0 to 120000. A larger or non-numeric value is refused when the scenario is read, not clamped. |
| `wait_until: {text: "Chat ended", timeout_ms: 90000}` | Poll until it is true: `text` shows, `no_text` is gone, `url` matches, `target` is visible, or `settled: true` (an SPA's router stopped changing the address and the page is quiet) (exactly one). Text is looked for in open shadow roots too. `timeout_ms` goes up to 300000; the default is the step timeout. `stable_ms` (up to 10000) requires the state to hold that long without a break. For what happens later: a timeout in the app, a cron job. |
| `reload_keeps: [TARGET, ...]` | Read each region's text and field values, reload the page, and read them again. A region that changed (back to "Nothing yet", a reset field) fails the step and is reported as a high `state` issue: what the user chose was kept only in memory. Also `{targets: [...], timeout_ms: N}`. |
| `expect_no_failures: [/public/v1, /api/shop/*/live]` | Fails when a request to one of these addresses answered 400 or more, or got no answer at all, since the scenario started, and lists them. A path also matches everything under it; `*` matches one part. `{paths: [...], since: step}` looks only since the step before. |
| `wait_for: TARGET` | Wait until the element is visible. `wait_for: {url: /dashboard}` waits for the address instead (the same as `wait_until: {url: /dashboard}`). |
| `screenshot: name` | Save a screenshot as an artifact of the run. |
| `inspect: name` | Save what the page is made of as files of the run: cleaned markup, visible text, the accessibility outline, speed numbers, the names and sizes (never the values) of cookies and storage keys, and a screenshot. `{name, parts: [html, text, outline, perf, storage, screenshot]}` saves only the parts named. It only reads the page. The MCP tool `inspect_page` runs this step on one address; `get_artifact` reads the files. |

### Assertions

| Step | Passes when |
|---|---|
| `expect_text: "words"` | The text is visible on the page (case-insensitive "contains"). When the only match is a message the scenario itself typed (a chat that echoes the visitor's line), the step waits for the app to write it too; if it never does, the step passes as **weak evidence**, said in its note and as a run notice. Check for a text only the app writes, or use `within` and `last`. In a journey a model planned (tag `ai`), the same words and numbers in another order or format also pass (`Kebab x40` / `40 × Kebab`), said in the note; with nothing like it the check fails; unless it has held before (earlier in this run or in an earlier run of the project), it is filed as an *unverified expectation* (see [Scenarios a model wrote](#scenarios-a-model-wrote)). Text inside a collapsed, hidden or not yet opened part of the page is not shown: assert it after the step that opens that part. Text inside a text field or textarea (or a message box being typed in) does not count; use `expect_value` for it. |
| `expect_no_text: "words"` | The text is not on the page. Waits up to `step_timeout_ms` for it to go, so put it after the step that removes it; a text that has not appeared yet passes at once. `{text: "words", stable_ms: 500}` requires it to stay gone for 500 ms (`expect_hidden` takes `stable_ms` too). |
| `expect_url: /part` | The address contains `/part`. Use `re:REGEX` for a regular expression. The check waits for a client-side redirect to finish. If the address it expects is one the app redirects away from, the failure says "the app redirects /a to /b" and counts as a scenario problem, not an app defect, whoever wrote the scenario. Assert the address as it is after redirects. |
| `expect_title: "words"` | The page title contains the words (`re:` works here too). |
| `expect_visible: TARGET` | The element is visible. A widget host of no size (`#chat-root` with a fixed launcher inside its shadow root) counts as visible when its content is shown. When an element exists but is not drawn, the failure says so and why. |
| `expect_hidden: TARGET` | The element is hidden or absent. |
| `expect_value: {target: TARGET, value: "x"}` | The field contains exactly `x`. |
| `expect_count: {target: TARGET, value: 3}` | Exactly 3 elements match. |
| `expect_status: 403` | The last page opened (or `request` sent) answered this status, or one of a list. |
| `expect_response: {url: /api/login, method: POST, status: 422}` | The page made that request and got that answer, e.g. a form refused with 422 (`status` may be a list, `url` may hold `*` and `?name=value` parameters that must be sent, `method` is optional; `expect_request` and `path` are other names for the step and for `url`). When it fails, the message quotes the start of the last answer's body. Declared answers are expected from the scenario's first step, so a form refused on purpose is not reported as a failed request. |
| `expect_cookie: {name: session, secure: true, http_only: true, same_site: Lax}` | The browser holds a cookie with that name and those attributes. Also `value` (exact), `contains`, `domain` (the cookie's domain, a leading dot does not matter). `absent: true` (with `name`, optionally `domain`) passes only when no such cookie is set. A bare name checks only that it is set. Waits up to `step_timeout_ms` for a cookie the page sets after loading. A failure lists the cookie names that are set and, for a cookie that is there, what differs; the value of a cookie that is HttpOnly or whose name looks like a session, token or key is never quoted. |
| `expect_storage: {key: theme, value: dark, kind: local}` | A `localStorage` (`kind: local`, default) or `sessionStorage` (`kind: session`) key holds the value. A stored text that is JSON is compared as JSON: `value: {cart: {count: 2}}` needs those keys with those values (more keys may exist), `value: 3` equals the text `3`, `value: true` equals `true`. Also `contains` (substring) and `absent: true`. A failure lists the keys that are there. |
| `expect_no_console_errors: true` | Fails when the page logged console errors or threw uncaught exceptions since it was opened (or since the previous `expect_no_console_errors`), and quotes them with the script address. `{ignore: ["ResizeObserver loop"]}` leaves out messages that hold one of the texts. Failed-to-load-resource messages count (the address and status are in the text); requests LeanQA's own network guard blocked do not. Errors logged while LeanQA runs its own probes do not count. |
| `expect_download: {click: TARGET, name: "report-*.csv", min_bytes: 1, max_bytes: 5000000, type: csv}` | Click the control and wait for the browser to download a file. Checks the file name (a glob, case-insensitive), the size in bytes, and the type: an extension (`csv`, `.pdf`) or a content type (`text/csv`, `image/*`; the answer's `Content-Type` when the page made one, else the one the file name suggests). The file is saved in the run's folder and listed with the step. A failure names the file that came (name, size, type) or says no download started. It is a click: in a scenario a model wrote, a control whose label says it changes data is not pressed without approval. |

Waiting assertions retry until the step timeout (`LEANQA_STEP_TIMEOUT_MS`, default 8000 ms; per project or
per run with the `step_timeout_ms` setting). `wait` and `wait_until` have their own limits above and are not
cut short by `step_timeout_ms`. A run has no overall time limit; a long wait still lets the run be paused or
cancelled within a second. A failed `expect_text` says how long it waited, what the page
showed instead, and names a dialog LeanQA left open only when it is still open at that moment.

A form request refused with 400, 409 or 422 is not reported as a failed request when the next
`expect_text` or `expect_visible` passes: the scenario showed that the refusal was the expected answer.

An `audit` step checks the page as it is at that step, without reloading it. Each finding names the
step it was taken after (`get_issue`), and a finding seen again lists the steps and pages.

After a `goto`, LeanQA closes only consent-type popups (cookie banners, newsletter and install prompts, rating
requests). A product tour, a confirmation or an error dialog stays open, so a scenario can check it. Every dialog
LeanQA closed, and how (a button, Escape), is in the step's note, and a failed `expect_*` step ends with "Before this
check LeanQA ..." listing what it did on the page. A dialog that later covers a `click` or `fill` is closed then,
and the step is tried once more.

### HTTP requests

```yaml
- request:
    method: POST
    path: /wp-json/my-plugin/v1/orders
    json: {product: 12, quantity: 1}
    as: session              # the scenario's cookies (default); anonymous sends none
    expect_status: 201       # or [200, 201]
    expect_json: {status: pending}   # every key given must match (a subset)
    save: {order_id: "$.id"}         # JSON path; later steps use ${order_id}
- request: {path: "/wp-json/my-plugin/v1/orders/${order_id}", expect_json: {quantity: 1}}
```

`json` or `form` gives the body, `headers` extra headers. On `/wp-json/` addresses the signed-in role's WordPress
nonce is sent as `X-WP-Nonce` (from `wpApiSettings` or `admin-ajax.php?action=rest-nonce`); `nonce: false` leaves it
out. Saved values are scenario variables: `${name}` is filled from them first, then from secrets, in paths, values
and targets.

For an answer that becomes right later (a webhook delivered by cron, a job that finishes), `retry_until` sends
the request again until it comes:

```yaml
- request:
    path: /wp-json/my-plugin/v1/deliveries/${id}
    retry_until: {json: {state: sent}, timeout_ms: 90000, every_ms: 2000}
```

`retry_until` takes `status` and `json` (defaults: the step's `expect_status` and `expect_json`, else any answer
below 400), `timeout_ms` (default 60000, at most 300000) and `every_ms` (default 2000). It retries only GET and
HEAD; any other method needs `resend: true` in it, because each try sends the write again. The step's note says
how many tries it took.

### A code or link from a test mailbox

A sign-up, a password reset or a two-step sign-in sends a message with a one-time code or a link. A `mailbox` step
reads it from a local [Mailpit](https://mailpit.axllent.org) (or MailHog) and keeps it for the steps after it:

```yaml
- fill: {target: {label: Email}, value: qa-user@example.test}
- click: {role: button, name: Send code}
- mailbox: {to: qa-user@example.test, subject: "Your code", pick: code, save_as: otp}
- fill: {target: {label: Code}, value: "${otp}"}
```

`pick: code` takes the first 4 to 8 digit number in the message (`pattern` is a regular expression instead; its first
group is the code). `pick: link` takes the first `http(s)` link, in the text or an `href` (`pattern` picks the first
link it matches, e.g. `/verify`). `to` and `subject` are case-insensitive "contains"; the newest message that matches
both is used, so give each run its own address or subject, because an older message that matches is read too. The
step waits up to `timeout_ms` (default 10000, at most 300000) for the message. `url` is the mailbox's address
(default `http://127.0.0.1:8025`); the API of Mailpit (`/api/v1/messages`) or MailHog (`/api/v2/messages`) is found
by itself. The step only reads (GET) and only a mailbox on this machine (`127.0.0.1`, `localhost`) or the address
in the project setting `mailbox_url`: a public mail service is never contacted. The saved value is masked in every
report. A failure says which messages were there (subject and recipient of the newest few). With no mailbox
answering, the step fails as an environment problem.

### Text that is only drawn in pixels

A banner image, a chart or a canvas has words that are not in the page's markup, so `expect_text` cannot see them.
`expect_image_text` takes a picture of a target (or of the visible page) and reads it:

```yaml
- expect_image_text: "Summer sale 40%"
- expect_image_text: {text: "Order failed", target: {css: "#status-canvas"}}
- expect_image_text: {text: "Sold out", target: {css: .banner}, absent: true}
```

The comparison ignores case and extra spaces. `contains` is true by default; `contains: false` needs everything read
to equal `text`; `absent: true` needs the words not to be read. `min_score` (0 to 1, default 0.5) is how sure the
reader must be of a line. The picture is read by local OCR first (`pip install 'leanqa[ocr]'`: free, on this
machine), then by a vision model, then by the connected agent if it can view images; the scenario asked for the
reading, so a model may be used when there is no local OCR. A failure quotes the first 300 characters that were read
and says which reader read them. When nobody can read the picture (no extra, no model, no agent) the step fails as
an environment problem with the reason, not as an app defect.

A failed step also reads its own failure screenshot with local OCR only (never a model, so it stays free) and lists
the lines that are on the screen but not in the page's markup as `screen_text` in the step's record, and in the
failure message ("Text on screen that is not in the page's markup: ..."). Without the extra nothing is added.

### Shell commands

A `command` step runs a shell command on this machine, in the project folder, to change what the app serves
between checks (wp-cli, artisan, a seed script):

```yaml
name: Widget theme
each: [{mode: dark}, {mode: light}]
setup:
  - command: "wp option update chatomatic_theme ${mode}"
steps:
  - goto: /hello-world/
  - click: {css: .launcher}
  - expect_text: "Theme: ${mode}"
teardown:
  - command: wp option update chatomatic_theme light
```

The long form is `{run, expect_exit: 0 (or a list), timeout_ms: 60000 (at most 600000), save: name, cwd:
sub/folder}`. A different exit code fails the step with the code and the end of the output; the step's record
keeps `command: {run, exit, output}`. `save` keeps the output as `${name}`. `LEANQA_BASE_URL` is set for the
command.

Commands run only when allowed: `commands: {allow: true}` in `leanqa.yml` (or in `settings`), or
`approve_side_effects=true` on the call. Otherwise LeanQA asks once per command; an unattended run does not run
it and the step fails, naming the setting.

### Widgets in shadow roots

Targets and text checks (`expect_text`, `expect_no_text`, `wait_until`) look into open shadow roots, so a chat
widget or web component is tested like the rest of the page. A CSS selector may start at the shadow host:
`click: {css: "#chatomatic-root .send"}` goes into its open root. A failed check quotes the text of each open shadow
root next to the page's own. A closed shadow root (`attachShadow({mode: "closed"})`) cannot be reached by any test
tool: a target aimed into one fails and says the root is closed.

### Screens that blank while they load

Many apps clear a header or a list while the request for the next screen is in flight. A check that something is
gone (`wait_until: {no_text: ...}`, `expect_no_text`, `expect_hidden`) passes at that moment, before the next screen
is there. When such a check passes while the page still has requests in flight, the step note and the run's
notices say so. Add `stable_ms` to require the state to hold:

```yaml
- click: {role: button, name: Skip}
- wait_until: {no_text: "Question 1 of", stable_ms: 500}
- expect_text: "Question 2 of"
```

Checking for the next screen's own text (the last line above) is the firmest form. The `flicker` check
(`checks: [scenarios, flicker]`) reports headings and status lines that go blank during a scenario click and then
come back. What it cannot measure (an image or a colour that changes) needs `ask_vision`.

### Scenarios that end on an action

A scenario whose last click, fill, select or press is not followed by a check (`expect_*`, `wait_until`,
`wait_for`) ends as **incomplete**: it ran, but nothing confirmed what that action should lead to. It does not fail
the run; the report counts it apart ("1 incomplete"). Each result lists the checks that ran (`checks`).

### Scenarios a model wrote

A check that a model wrote, in a journey LeanQA planned from a goal, is judged differently from one you wrote.
When it fails, it is an app defect only if the same check has held before, earlier in the run or in an earlier run
of the project. Otherwise it is an **unverified expectation**: the issue is titled `Unverified expectation in
scenario "…" (step N)`, has `details.unverified = true` and cause `scenario`, and counts in the run's summary
(`unverified_expectations`) and report (a line starting `UNVERIFIED:`). A check that held before and fails now says
`(this expectation held before: …)` and is the app's. Scenarios you write yourself are not affected.

### Fields inside iframes and Stripe test payments

A target may name a frame: `fill: {target: {label: Card number, frame: js.stripe.com}, value: "4242..."}`
(a part of the frame's address or name). Without `frame`, an element not found on the page is looked for in every
iframe, and the step's note says which frame it was in.

```yaml
- stripe_test_pay: {card: "4242424242424242", expiry: "12/34", cvc: "123", postal: "10001", expect: success}
- stripe_test_pay: {card: "4000000000000002", expect: declined}
```

`stripe_test_pay` fills Stripe's card fields (hosted Checkout or Elements, in their iframes) and pays. It types only
Stripe test cards, and only on a page that shows test mode (`cs_test_` in the address or a "Sandbox" / "Test mode"
badge); anything else is refused before a digit is typed. A decline is reported as the step's result: with
`expect: declined` the step passes on it.

### Smart steps (no AI)

| Step | What it does |
|---|---|
| `crawl: {max_pages: 25, depth: 3}` | Visit every reachable page of the same origin (breadth first, starting from the current page and the project's known routes) and audit each one. Optional: `audits: [...]` to limit the audits, `start: [/a, /b]` extra start pages, `use_routes: false`. Logout, delete and download links are not followed; at most 3 pages per URL pattern (`/product/1`, `/product/2`, ...). |
| `audit: [a11y, perf, layout, images, links, seo, security, i18n, visual, network]` | Audit the current page now (all audits if no list is given). |
| `fuzz_forms: {max_forms: 8}` | Submit every form empty, with invalid values, with hostile and international text, and with a double click. Asks permission first. |
| `keyboard_nav` | Press Tab through the page like a keyboard-only user. |
| `not_found` | Open an address that cannot exist and check the answer. |
| `slow_network` | Load the page on an emulated slow connection (about 400 kbit/s, 400 ms latency). |
| `throttle: slow-3g` | Slow the network and CPU for the rest of the scenario (until the next `throttle` or its end, when everything is reset): `slow-3g`, `fast-3g`, `slow-4g`, `offline`, `none`; or `{network: slow-4g, cpu: 4}` (cpu is a slowdown from 1 to 20), or `{latency_ms: 300, down_kbps: 800, up_kbps: 300, cpu: 6}`. Chromium. See [checks.md](checks.md#conditions-throttle-offline). |
| `offline: [/pricing]` | Open each page with the connection cut (a service worker may serve it; otherwise an info note), then click one safe control while offline: the page must not break. No list: the open page. |
| `unused_code: [/]` | Load each page with code coverage on and report JavaScript and CSS of the page's own host that is loaded but never runs (Chromium). |
| `memory: {path: /list, rounds: 5, mode: spa}` | Open a page again and again (or, with `mode: spa`, click its first safe control) and read the JavaScript heap after each visit: does it keep growing? Rounds 1 to 10 (Chromium). |
| `nav_resilience` | Back, forward and reload in the middle of a journey. |
| `ask_agent: {kind: db_query, question: "..."}` | Hand one check to the coding agent that started the run (a database query after an order, a seeder, a command), within the capabilities it declared. See [protocol.md](protocol.md). |

What each of these reports: [checks.md](checks.md).

`goto`, `click`, `dblclick` and `hover` are done like a person: the mouse moves there and the page scrolls
with the wheel, and `goto` clicks a visible link to that address when the page has one (settings
`real_input` and `click_links` turn this off).

### Vision (optional, needs a vision model)

| Step | Meaning |
|---|---|
| `ask_vision: "Is the product photo fully visible?"` | Takes a screenshot and asks the vision model a yes/no question. "No" fails the step. Without a vision model the step is skipped (not failed). |

## Healing: what happens when the page changes

Only steps that act on the page heal: `click`, `fill`, `select`, `hover`, `check` and the like. Checks
(`wait_for` and every `expect_*` step) never heal, and never reuse an earlier heal: a check that does not
find what it names fails, and its message names the closest element on the page ("closest on the page:
h2 “Change this order”, 86%") so you can see what was there instead.

When an action's target is not found as written (after waiting for the step timeout), LeanQA tries, in order:

0. **The same field as earlier in this run.** A field a `fill` step found is remembered for the run. When a
   later `fill` with the same target misses because the app changed the field's placeholder or label
   ("Type your message…", then "Search…"), the very same element is used if it is still shown and editable.
   The step is shown as healed with the new placeholder. Another field is never guessed.
1. **A heal remembered from an earlier run** of this project.
2. **Fuzzy matching, locally.** The words of the target (name, label, text, placeholder, alt, title,
   test id) are compared with the visible interactive elements of the page (their text, ARIA label,
   label, placeholder, name, id, test id, title, alt). The best candidate is used only if it scores at
   least 84% and beats the runner-up by at least 4 points; a matching role adds a little, a different
   role costs a lot.
3. **A text model**, only if AI is enabled and step 2 was not confident: the model gets a list of the
   page's interactive elements (id, role, text, at most 40) and picks one or none. See [ai.md](ai.md).

A heal is stored with a durable description of the element (test id, id, role + name, label,
placeholder or text) and reused next time. The step is shown as **healed** (`~` in the terminal), the
run's first line counts healed steps, and a `low` issue "Test target changed" tells you to update the
scenario if the change is permanent.
Targets with no words (pure CSS or XPath) cannot be healed.

## Signing in

LeanQA signs in by itself. When a page the run opens sends the browser to a sign-in screen, the screen
is recognised from the page alone (a password field; or a phone, email or code field together with a
sign-in address, a redirect, or a "Log in" / "Sign in" heading or button), filled in and submitted. Flows
in several steps (email, then password; phone number, then a code sent by SMS, including one box per
digit) are followed step by step. The pages that only showed the sign-in screen are then opened again,
signed in, and every later scenario starts with the same session.

Where the details come from, first match wins:

1. `LEANQA_SIGNIN_USER`, `LEANQA_SIGNIN_PASSWORD`, `LEANQA_SIGNIN_OTP` in the environment;
2. the project's settings, *Sign in* section (`{"settings": {"signin": {"identifier": "...", "password":
   "...", "otp": "..."}}}` through the API; the API never returns the password);
3. the project's own code, when the app runs on your machine (`localhost`, `127.0.0.1`, `*.test`,
   `*.local`): accounts written in seeders and fixtures (`database/seeders`, `db/seeds.rb`,
   `prisma/seed.*`, ...), a fixed development code in config or `.env` (`fixed_code`, `OTP_TEST_CODE`,
   ...) or in the tests, and an invite or referral code from a seeder. The log says which file each
   value came from. At most 4 such values are tried per run, so an account is never locked; a refused
   one moves on to the next or to asking. Turn off with `"signin_from_code": false`;
4. asking: the run pauses (status `waiting_signin`) and the panel, the terminal (`leanqa run`) or the
   requesting agent (`answer_signin`, or `answer_request` with JSON) is asked for exactly the fields the screen shows.
   With an authenticator secret (`LEANQA_SIGNIN_TOTP_SECRET` in `secrets`, `signin.env_file` or the
   environment, or a role's `totp_env`), a screen that asks for a code gets a fresh one and nobody is asked.
   The panel opens
   the prompt on whatever page is showing with the cursor in its first field, its tab title blinks, and a
   desktop notification appears (`LEANQA_NOTIFY`); in the test browser the awaited field is outlined
   and a card says what the run is waiting for. A run a coding agent started does not notify or open
   the prompt: the agent is asked, and the panel only lists the request. Answers are
   kept in memory for this run only unless *Remember* is ticked. *Continue without signing in* goes on
   and reports the pages that could not be tested. When nobody is watching the run, it does not wait.

### Without a password

A role declared in `leanqa.yml` can sign in with session cookies a command prints, instead of a password. For
WordPress, `via: wp-cli` uses wp-cli's own `wp_generate_auth_cookie` for the account `cookie_user`:

```yaml
commands: {allow: true, wp: "ssh qa@site wp --path=/srv/www"}
signin:
  preset: wordpress
  roles:
    editor: {via: wp-cli, cookie_user: qa-editor}
```

Any other stack: `cookie_command` prints the cookies (JSON `[{name, value, path}]`, a Playwright storage state,
or `Set-Cookie` lines); `{user}` in it is `cookie_user`. The cookies must open the role's `check_url`, else the
sign-in form is used with the role's `*_env` values. The command runs under `commands.allow`, like a `command`
step; its output is never logged, and the cookie values are masked everywhere.

### One conversation, one address

A chat widget that limits messages per IP throttles a whole test run when every conversation comes from the same
gateway. `network.client_address` in `leanqa.yml` gives each scenario (`per: scenario`), each `each:` row
(`per: row`) or the run (`per: run`) its own address from a pool, sent as `X-Forwarded-For` (or `header`) to the
app's own origin only:

```yaml
network:
  client_address: {pool: 10.77.0.0/16, per: row}
```

A scenario can set its own (`client_address: 10.77.0.5`) or none (`client_address: false`); `${client_address}`
holds it. The rate-limit back-off is kept per address. It only works where the app trusts that header from your
gateway, so it is for your own site. A request step the app answers with 429 (when the scenario did not expect
429) is an environment problem, not an app defect.

To protect real accounts, a refused sign-in is tried twice at most, sign-in forms are left out of form
testing, and the values are never shown in steps, errors or logs. A sign-in page reached through a
plain link (no redirect) is only used when the details are already known, so a "Log in" link on a
public page never triggers a question. A fixed verification code is only useful in test environments;
otherwise the code is asked for each time.

A screen that is unclear (only a phone or email field and one other hint) is shown to the cheapest
configured text model as a short list of field labels, never values. Without a text model, such a
screen is treated as an ordinary page and the run log says which model to add. Turn the whole feature
off with `"auto_signin": false`.

### Sign-in steps

For screens the automatic sign-in cannot handle (captchas, single sign-on on another site), write the
steps yourself in the project's settings (*Sign in → Advanced*). They run once at the start of a run,
instead of the automatic sign-in.

## Setup steps: run before every scenario

Cookies and storage are cleared between scenarios, so each scenario starts logged out. To log in
first, give the project **setup steps** in the project settings (panel) or through the API
(`PATCH /api/projects/{id}` with `{"settings": {"setup_steps": "..."}}`). They are a YAML list of
steps, run before every scenario and not shown as steps of their own:

```yaml
- goto: /login
- fill: {target: {label: Email}, value: qa@example.com}
- fill: {target: {label: Password}, value: test-password}
- click: {role: button, name: Sign in}
- expect_url: /dashboard
```

Use a dedicated test account. The values are stored in plain text in LeanQA's local database.

## Viewports

A scenario runs at the size given by `viewport:`. To check the same journey on a phone, copy it with
`viewport: mobile`, or switch in the middle with a `viewport:` step. Layout, accessibility, image and
visual checks are repeated per viewport; the other audits run once per page.

## A non-English, right-to-left example

Targets match the text people see, so scenarios work in any language:

```yaml
name: Produktsuche (mobil)
viewport: mobile
tags: [de]
steps:
  - goto: /de
  - expect_text: Beispielshop
  - fill: {target: {placeholder: Suchen}, value: Buch}
  - press: Enter
  - expect_url: re:q=
  - click: {role: link, name: Anmelden}
  - expect_visible: {role: button, name: Konto öffnen}
```

To make dates, numbers and `Accept-Language` match your audience, set the project's `locale` (for
example `fa-IR`) and `timezone` (for example `Asia/Tehran`) settings.

## Recording instead of writing

The companion extension (loaded automatically into the test browser, or by hand from
`src/leanqa/extension`) has a recorder: press *Start recording*, use the site, press *Stop*. Clicks,
typing, selects, checkboxes, Enter and typed-in addresses become steps with semantic targets.
Passwords are recorded as `"<password>"`. *Save to LeanQA* stores the result in a project. Details
and limits: [`src/leanqa/extension/README.md`](../src/leanqa/extension/README.md).

## Exporting to plain pytest + Playwright

No lock-in: `GET /api/projects/{id}/export.py` returns every scenario of a project as a pytest file
that uses only Playwright. Smart steps have no Playwright equivalent and become comments.
`expect_cookie`, `expect_storage` and `expect_download` are exported as Playwright code; `expect_no_console_errors`,
`expect_request`, `expect_response`, `expect_image_text` and `mailbox` have none and become comments.

```python
"""Exported from LeanQA. Run with: pip install pytest-playwright && pytest"""
import re

from playwright.sync_api import Page, expect

BASE_URL = 'http://127.0.0.1:8765'

def test_sign_in(page: Page) -> None:
    # Sign in
    page.goto(BASE_URL + '/login')
    page.get_by_label('Username').first.fill('demo')
    page.get_by_label('Password').first.fill('demo123')
    page.get_by_role('button', name='Sign in').first.click()
    expect(page).to_have_url(re.compile('/dashboard', re.I))
    expect(page.get_by_text('Welcome back').first).to_be_visible()
```

## Translating existing tests

When you add a project folder, files that look like browser tests are translated line by line:
Playwright (JS/TS and Python), Cypress, Selenium (Python, Java, JS) and WebdriverIO. Navigation,
clicks, typing, checks, selects, key presses and common assertions are understood; `beforeEach`
blocks become the first steps. The translation is deliberately conservative: a statement it does not
understand is skipped, not guessed. Unit and API tests are not translated; their names are kept as
hints for the planner. Re-analysing a project updates translated scenarios and keeps the ones you
wrote.

Addresses built from templates: a leading `${base}`, `${baseUrl}`, `${BASE_URL}`, `${url}` or
`${process.env.BASE_URL}` becomes a relative path. Any other template (`${id}`, `{{ url }}`) rejects the whole test
instead of opening a broken address; `list_scenarios` lists each rejected test with its reason, and a re-analysis
removes earlier imports that are now rejected. LeanQA never opens an address that still holds `${`, `{{` or `%7B`.

## YAML errors

A scenario or `leanqa.yml` that is not valid YAML is refused with the line and column, the line itself and a caret
under the problem. An unquoted `name:` holding `": "` (`name: Checkout: guest`) is quoted automatically.
