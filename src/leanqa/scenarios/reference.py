"""The scenario format, described once. Shown to models, to coding agents (MCP) and in the docs."""

DSL_REFERENCE = """\
A scenario is YAML: {name, steps: [...], viewport?: desktop|tablet|mobile, tags?: [...], role?: ROLE,
setup?: [...], teardown?: [...], variables?: {name: value}, each?: [{name: value}, ...], fresh?: true,
client_address?: 10.77.0.5 | false}.
setup steps run first; teardown steps run last, also after a failed step (put back what setup changed).
variables are ${name} values from the start. each runs the scenario once per row, named "Name [k=v]", with the
row's values as ${name}: e.g. each: [{mode: dark}, {mode: light}] with command: "wp option update x ${mode}".
fresh: true starts the scenario in a new tab with every opened site's storage cleared (a chat that remembers the
last conversation); a signed-in run keeps only its sign-in. Each run already starts clean, and sessionStorage is
cleared between scenarios.
client_address: the address this scenario sends to the app (X-Forwarded-For, or network.client_address.header),
over the pool network.client_address gives each conversation; false sends none. ${client_address} holds it.
role names an account declared in the project file (signin.roles, see get_project_file_format): the scenario runs
signed in as that role. Without a role it runs signed out (and crawls run once more for every declared role).
When LeanQA signed in before the scenarios (the start page asked for it), every scenario starts with that session:
a goto: /login then lands in the app, and the step says "already signed in: /login redirected to /dashboard".
signed_in: false starts the scenario signed out and signs nothing in for it (a scenario that tests the sign-in
itself); the run's session comes back after it. Not with role.
Each step is a single-key mapping. TARGET is {role, name} | {label} | {placeholder} | {text} | {testid} |
{css} | {xpath} (prefer role/label/text; they survive redesigns). While a modal dialog is open, {role, name} looks in the
dialog first. An action that finds several elements with different names uses the exactly named one, else fails with the
candidates listed (add exact: true or nth: N); a control repeated on every row uses the first. selector is accepted as another name for css. Paths are relative to the project URL.
A TARGET may add frame: "part of the frame's address or name" (e.g. {label: Card number, frame: js.stripe.com})
to look only inside that iframe; without it, a field not found on the page is looked for in every iframe.
Open shadow roots (a chat widget, a web component) are searched by every target and text check: css: "#host
.send" starts at the shadow host and goes into its open root. A closed shadow root cannot be reached by any tool;
a target aimed into one fails saying so.

Navigation   - goto: /path          - back / forward / reload        - viewport: mobile
             - goto: {path: /wp-admin/options.php, expect_status: 403}   (or [401, 403]): the page must answer
               that status; the 4xx is then the expected result, not an error, and the page is not audited
             goto keeps the query string and #hash exactly, and waits for an app's router to stop changing the
             address; when the app moved to another path its note says "the app moved to ..." (and a run's paths
             include the page it moved to). After it, only consent-type popups are closed (cookie
             banners, newsletter, install prompts); a product tour, confirm or error dialog stays open so the
             scenario can check it. Every dialog LeanQA closed is in the step's note and in a failed check's
             message ("Before this check LeanQA ...").
Actions      - click: TARGET        - dblclick: TARGET   - hover: TARGET   - check: TARGET   - uncheck: TARGET
             - fill: {target: TARGET, value: "text"}     - select: {target: TARGET, value: "Option"}
             fill acts only on a text field (input, textarea, contenteditable), select on a select list, check and
             uncheck on a checkbox, radio or switch: a link or a text that mentions the label never stands in for
             one, and a missing one fails with the fields that are there.
             - upload: {target: TARGET, value: path/to/file}                - press: Enter
             - wait: 500 (ms, 0 to 120000)  - wait_for: TARGET   - screenshot: name
             - inspect: name (saves the page's markup, visible text, accessibility outline, speed numbers, cookie and
               storage names and a screenshot as files of the run; or {name, parts: [html, text, outline, perf,
               storage, screenshot]})
             - wait_until: {text: "Chat ended", timeout_ms: 90000}   polls until it is true (also no_text, url,
               target, or settled: true for an SPA route that stopped changing); timeout_ms up to 300000, default
               the step timeout. For what happens later (a timeout in the app, a cron job). There is no time limit
               for a whole run.
             - stable_ms: N (wait_until, expect_no_text, expect_hidden; up to 10000): the state must hold N ms
               without a break. An app that clears a header while it loads the next screen passes a plain "gone"
               check at once: {no_text: "Question 1 of", stable_ms: 500} waits until the next screen is there.
             A scenario whose last click, fill, select or press is not followed by a check (expect_*, wait_until,
             wait_for) is reported as incomplete, not passed: end each path with what it should lead to.
Assertions   Each waits up to the step timeout for the page to match, then fails. A check passes only on what it
             names: it is never matched by similarity (a failed one names the closest element on the page instead).
             - expect_text: "words"     the page's visible text contains the words (case-insensitive substring;
                                        no regex). Also {text: "words"}. Text in a collapsed or hidden part
                                        is not visible: open that part first. Text inside a text field or
                                        textarea does not count; use expect_value for it.
             - expect_no_text: "words"  the visible text does not contain them (waits for it to go)
             Both take {text: "words", within: TARGET, last: N}: only the text of the elements TARGET
               matches (the last N of them), e.g. the newest chat reply, not the whole transcript:
               expect_no_text: {text: "Saturday", within: {css: .message}, last: 1}
             - expect_url: /part        the address contains /part; re:REGEX matches a regular expression.
                                        It is the address after redirects: name where a route lands.
             - expect_title: "words"    the title contains the words; re:REGEX allowed
             - wait_for: TARGET         an element is visible (e.g. wait_for: {text: "Order received"});
                                        wait_for: {url: /dashboard} waits for the address (= wait_until url)
             - expect_visible: TARGET   - expect_hidden: TARGET
             - reload_keeps: [TARGET, ...]  reload, then each region shows the same text and field values as
                                        before (state kept only in memory resets: a high `state` issue)
             - expect_no_failures: [/public/v1, /api/*/live]  no request to these addresses answered 400+
                                        or went unanswered since the scenario started (a path is also a
                                        prefix; {paths: [...], since: step} looks only since the step before)
             - expect_value: {target: TARGET, value: "x"}   a field's value equals x
             - expect_count: {target: TARGET, value: 3}     exactly that many matching elements
             - expect_status: 403 (or [401, 403])   the status of the last page opened or request sent
             - expect_response: {url: /api/login, method: POST, status: 422}   the page made that request and got
               that answer (expect_request is the same step; status may be a list; url may hold * and ?name=value
               parameters that must be sent; path is another name for url). Declared answers are expected from the scenario's
               first step on, so a refused form is never reported as a failed request. Without this step, a
               400/409/422 is still not reported when a later expect_text or expect_visible in the scenario
               passes, or when the same request is sent again and succeeds (a confirm-then-retry flow).
             - expect_cookie: {name: session, value?, contains?, domain?, secure?, http_only?, same_site?}
                                        the browser holds that cookie with those attributes (same_site: Strict, Lax
                                        or None); absent: true (with name, domain) says it must not be set. A failure
                                        lists the cookie names set; a session-like value is never quoted
             - expect_storage: {key: theme, value?, contains?, kind: local|session, absent?: true}
                                        a localStorage (default) or sessionStorage key holds the value. A stored
                                        JSON text is compared as JSON (an object by the keys given: value: {a: 1});
                                        a failure lists the keys that are there
             - expect_no_console_errors: true   (or {ignore: ["ResizeObserver loop"]}) the page logged no console
                                        error and threw no uncaught exception since it was opened, or since the
                                        last expect_no_console_errors (messages holding an ignore text do not count)
             - expect_download: {click: TARGET, name?: "report-*.csv", min_bytes?, max_bytes?, type?}
                                        click the control and wait for the browser to download a file: its name
                                        (glob), size, and type (an extension like csv, or a content type like
                                        text/csv or image/*); the file is kept in the run's folder. It is a click:
                                        a model-written scenario does not press a control whose label says it
                                        changes data unless side effects are approved
             - expect_image_text: "Sale 40%"   (or {text, target?: TARGET, contains?: true, absent?: true,
                                        min_score?: 0.5}) text that is only drawn in pixels (a banner image, a
                                        canvas, a chart): LeanQA takes a picture of the target (default: the
                                        visible page) and reads it, local OCR first (pip install 'leanqa[ocr]'),
                                        then a vision model, then the agent that views images. Compared ignoring
                                        case and extra spaces; contains: false needs the whole text to equal it;
                                        absent: true needs it not read. A failure quotes what was read; when
                                        nobody can read it fails as an environment problem, not an app defect
             There is no assert_* step: the checks are the expect_* steps and wait_for.
HTTP         - request: {method: POST, path: /wp-json/my-plugin/v1/items, json: {title: "QA"}, as: session,
                         expect_status: 201, expect_json: {status: open}, save: {item_id: "$.id"}}
               sent with the scenario's cookies (as: session, the default) or none (as: anonymous); json or form
               body, headers. expect_json: every key given must match (a subset). save stores values by JSON path
               ($.a.b[0]) as scenario variables, used later as ${item_id} in paths, values and targets. On
               /wp-json/ the WordPress nonce (X-WP-Nonce) is added for the signed-in role (nonce: false sends none).
               retry_until: {status: 200, json: {state: sent}, timeout_ms: 90000, every_ms: 2000} sends it again
               until that answer comes (default: its expect_status / expect_json); a POST needs resend: true.
Mailbox      - mailbox: {pick: code, save_as: otp, to?: user@example.com, subject?: "verify", pattern?,
                         url?: http://127.0.0.1:8025, timeout_ms?: 10000}   waits for the newest message of a local
               Mailpit (or MailHog) that matches to and subject, takes its one-time code (default: 4 to 8 digits;
               pattern is a regex, its first group is the code) or, with pick: link, its first link (pattern
               narrows which), and saves it as ${otp} for later steps. It only reads, and only a mailbox on this
               machine (127.0.0.1, localhost) or the address in the project setting mailbox_url. The saved value
               is masked in every report.
Commands     - command: "wp option update chatomatic_mode dark"   or {run, expect_exit: 0, timeout_ms: 60000,
                         save: name, cwd: sub/folder}   a shell command on this machine, in the project folder
               (LEANQA_BASE_URL is set). Fails on another exit code, with its output; save keeps its output as
               ${name}. Runs only when allowed: commands: {allow: true} in leanqa.yml (or settings), or
               approve_side_effects=true; otherwise the user is asked (an unattended run: not run).
Payments     - stripe_test_pay: {card: "4242424242424242", expiry: "12/34", cvc: "123", name: QA, postal: "10001",
                                 expect: success}   fills Stripe card fields inside their iframes and pays.
               Only Stripe test cards, and only on a page that shows test mode (cs_test_ in the address or a
               "Sandbox"/"Test mode" badge): anything else is refused before a digit is typed. A decline ("Your card
               was declined") is reported as the result; expect: declined (card 4000000000000002) passes on it.
Smart steps  - crawl: {max_pages: 25, depth: 3}   visit every reachable page and audit each one
             - crawl: {interact: true}           ...and click its buttons, tabs, menus and dialogs one by one
               A crawl starts at the page the scenario is on (with its query) and keeps the session. max_pages: 1
               clicks only that page's controls; stay_under: "/admin/settings" (a path or query prefix such as
               "/wp-admin/admin.php?page=my-plugin", or "here") keeps links and clicks inside one area.
(no AI)      - audit: [a11y, perf, layout, images, links, seo, security, i18n, visual, network]   audit the current page
               as it is now, without reloading it (open dialogs, typed values and errors included); each finding
               names the step it was taken after
             - fuzz_forms           empty / invalid / hostile / double submissions on every form
             - keyboard_nav         tab through the page like a keyboard-only user
             - not_found            how the site answers an unknown address
             - slow_network         first render on a slow connection
             - throttle: slow-3g    slower network and CPU for the rest of the scenario (slow-3g, fast-3g, slow-4g,
                         offline, none; or {network: slow-4g, cpu: 4}, {latency_ms: 300, down_kbps: 800, cpu: 6}:
                         cpu is a slowdown from 1 to 20). Page timings taken meanwhile are marked throttled.
             - offline: [/pricing]  the page opened with no connection (a service worker may serve it: otherwise an
                                    info note), then one safe in-page action while offline must not break it
             - unused_code: [/]     JavaScript and CSS a page loads but never runs (Chromium only)
             - memory: {path: /list, rounds: 5, mode: spa}   the JS heap after each visit: does it keep growing?
                                    (Chromium only; mode: spa clicks an in-page control instead of reloading)
             - nav_resilience       back, forward and reload
Vision       - ask_vision: "yes/no question about how the page looks"   (needs a vision model; else skipped)
Agent        - ask_agent: {kind: db_query, question: "How many orders does user demo have?", expect: "3"}
               a check LeanQA cannot do itself, answered by the coding agent behind the run (kinds: question,
               db_query, command; expect is optional, re:REGEX allowed). Skipped when no agent answers.

Every page a scenario visits is audited automatically (console errors, failed requests, accessibility,
layout, images, links, SEO, security headers, text/encoding), so scenarios only need to describe the flow.
A step fails, even when its own check passed, if the app's own code throws an uncaught exception meanwhile, or if
a page it opens is left with an empty main area. (Crawls and other smart steps report such errors as issues.)

Imported tests (Playwright, Cypress): a leading ${base}, ${baseUrl}, ${BASE_URL} or ${process.env.BASE_URL}
becomes a relative path; any other template (${id}, {{ url }}) rejects the test, and list_scenarios says why. An
address that still holds ${, {{ or %7B is never opened.

Secrets: never write a password into a scenario: it is stored with it. Write ${NAME}, e.g.
  - fill: {target: {label: Password}, value: "${QA_ADMIN_PASSWORD}"}
and pass the value as run_project(secrets={"QA_ADMIN_PASSWORD": "..."}), in the file leanqa.yml signin.env_file
names, or in LeanQA's environment. It is filled in when typed and redacted from every report.
${totp:NAME} is the current authenticator code for the TOTP secret in the secret NAME (two-step verification):
  - fill: {target: {label: Authentication code}, value: "${totp:QA_ADMIN_TOTP}"}
LeanQA's own sign-in makes these codes itself from LEANQA_SIGNIN_TOTP_SECRET (or a role's totp_env).

Example:
name: Sign in
steps:
  - goto: /login
  - fill: {target: {label: Email}, value: user@example.com}
  - fill: {target: {label: Password}, value: "${QA_USER_PASSWORD}"}
  - click: {role: button, name: Sign in}
  - expect_url: /dashboard
  - expect_text: Welcome
"""
