# Scenarios: your own user journeys

Write a journey yourself when you know it: it is exact and costs no model call. get_scenario_format has the full
reference (every step, every target form). This page is only the short version. Check first, without a browser:
```call
validate_scenarios(scenarios='name: Sign in\nsteps:\n  - goto: /login\n  - expect_text: Sign in\n')
```
```text
Valid: “Sign in” (2 steps).
```
A mistake names the step and the closest valid word:
```text
The scenarios are not valid: step 1: unknown action 'gotoo' (did you mean goto?). See get_scenario_format for the steps and an example.
```

## Ways to pass scenarios (test_website, validate_scenarios; scenario_yaml for add_scenario)
- YAML text, one scenario, or a `scenarios:` key with a list.
- One object: {"name": "Home", "steps": [{"goto": "/"}, {"expect_text": "Welcome"}]}.
- A list of objects, or of YAML strings, one scenario each.
- A bare list of steps: it becomes one scenario named "Agent scenario".
Given scenarios are the whole selection: a goal adds nothing to them. Add checks with checks=[...] or paths=[...].
By default they run once. save_scenarios=true on test_website keeps them in the project (same name: replaced);
add_scenario(project_id='PROJECT_ID', scenario_yaml='...') saves one; run_project(project_id='PROJECT_ID') runs the saved ones.

```call
test_website(url='http://127.0.0.1:PORT', checks=['none'], scenarios=[{"name": "Sign in", "steps": [{"goto": "/login"}, {"fill": {"target": {"label": "Password"}, "value": "${QA_PASSWORD}"}}, {"click": {"role": "button", "name": "Sign in"}}, {"expect_url": "/dashboard"}]}], secrets={"QA_PASSWORD": "PASSWORD"})
```
```text
Run RUN_ID: PASSED in 5s. Scenarios: 1/1 passed. Pages: 2. [...]
SCOPE: the whole site; checks: none (only the given scenarios ran; console errors and failed requests were watched).
STATE: done
No issues found.
NEXT: nothing to fix. get_coverage('RUN_ID') shows what was tested and what was not; run again after the next change.
Scenarios not saved (save_scenarios=true).
```
A scenario that ends on an action (click, fill, press) with no check after it is reported incomplete: end with an expect_* step.

## Most used steps
Target: {role: button, name: Sign in} | {label: Email} | {placeholder: ...} | {text: ...} | {testid: ...} | {css: ...}. Prefer role, label, text.

| Step | Example |
|---|---|
| goto | `- goto: /products` or `- goto: {path: /admin, expect_status: 403}` |
| click | `- click: {role: button, name: Add to cart}` |
| fill | `- fill: {target: {label: Email}, value: a@b.c}` |
| select | `- select: {target: {label: Country}, value: Norway}` |
| check, uncheck | `- check: {label: I agree}` |
| press | `- press: Enter` |
| wait_for | `- wait_for: {text: Order received}` (an element is visible) |
| wait_until | `- wait_until: {text: Chat ended, timeout_ms: 90000}` (polls; up to 300000) |
| expect_text | `- expect_text: Thank you` (visible text contains it; no regex; text inside a text field or textarea does not count, use expect_value) |
| expect_no_text | `- expect_no_text: Error` |
| expect_url | `- expect_url: /dashboard` (after redirects; `re:REGEX` allowed) |
| expect_visible, expect_hidden | `- expect_visible: {role: dialog}` |
| expect_count | `- expect_count: {target: {css: .row}, value: 3}` |
| expect_status | `- expect_status: [401, 403]` (last page or request) |
| request | `- request: {method: POST, path: /api/items, json: {title: QA}, expect_status: 201}` |
| screenshot | `- screenshot: cart` |
| audit | `- audit: [a11y, seo]` (the page as it is now, without reload) |
| crawl | `- crawl: {max_pages: 25, depth: 3}` (adds `interact: true` to click controls) |
| ask_agent | `- ask_agent: {kind: db_query, question: How many orders?, expect: "1"}` hands a check to you; see get_guide(topic='requests') |

There is no assert_* step: the checks are the expect_* steps and wait_for. Other steps (hover, dblclick, upload, back,
reload, viewport, expect_value, expect_title, expect_response, expect_cookie, expect_storage,
expect_no_console_errors, expect_download, expect_image_text (text drawn in a banner or canvas, read by OCR), mailbox, reload_keeps, command, fuzz_forms, keyboard_nav,
not_found, slow_network, offline, unused_code, memory, throttle, inspect, nav_resilience, stripe_test_pay, ask_vision) and scenario keys (role, setup, teardown, each,
variables, viewport, fresh) are in get_scenario_format.

## Secrets
Never write a password into a scenario: it is stored with it. Write ${NAME} and pass secrets={"NAME": "value"} on
test_website, run_project or resume_run. ${totp:NAME} is the current authenticator code for the secret NAME.
add_scenario warns when a password-like field gets a literal value.

## Sign in as a role
A scenario with `role: admin` runs signed in as that role of leanqa.yml (signin.roles; get_project_file_format).
Without a role it runs signed out.
