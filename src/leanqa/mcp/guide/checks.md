# Checks, and how to test only part of a project

Every page a run opens is always watched for console errors, uncaught exceptions, failed requests (4xx, 5xx) and
crashes. Everything below runs in plain Python, with no model. get_capabilities prints this list from the server.

## Names for checks=[...]
Page audits (run on each page opened):
- a11y: accessibility (axe-core): contrast, labels, roles, headings, landmarks. Also runs once per viewport.
- perf: load timings (LCP, CLS, TTFB) and page weight. A timing is measured again before it is filed; on a busy machine it is filed as info.
- layout: sideways overflow, tiny tap targets, broken layout.
- images: broken, stretched, oversized, blurry images.
- links: broken links, redirects that lead nowhere.
- seo: title, description, viewport, headings; also canonical, Open Graph, hreflang, JSON-LD, robots.txt, sitemap.xml.
- security: security headers, cookies, mixed content, password over http; also CSP, SameSite, CORS, SRI, exposed .env and .git files.
- i18n: right-to-left text, garbled encoding, unrendered placeholders such as {{ name }}.
- visual: pixel difference from the accepted baseline (first sight of a page stores it).
- network: what makes a page slow or heavy on the wire, read from the run's request log: uncompressed text, files without caching, slow answers, redirect chains, repeated requests, heavy images, third-party weight, HTTP/1.1. Needs capture_network (default summary), else it says it did not run.
- html: markup the server sends, read from the served source: duplicate ids, missing doctype, lang or charset, misnested or unclosed tags, deprecated elements.
Flow checks (their own steps):
- clicks: every button, tab, menu and dialog is clicked once and its effect checked. Buttons whose label changes data are skipped without approval.
- forms: empty, invalid, hostile (XSS) and double submissions; field rules. Needs consent (approve_side_effects, or it asks).
- keyboard: Tab order, focus traps, visible focus.
- slow_network: the page on a slow mobile connection.
- offline: the page with the connection cut: works offline (service worker), or info; breaks when a click fetches offline (low).
- unused_code: JavaScript and CSS a page loads but does not run (Chromium coverage), per file.
- memory: the page opened again and again; memory that keeps growing after garbage collection.
These three are not in the default set: name them in checks=[...], or use the steps. The step throttle: slow-3g | fast-3g | slow-4g | offline, or {network, cpu: 1-20}, slows the rest of a scenario; speed findings made under it say so.
- nav_resilience: back, forward and reload in the middle of a journey.
- not_found: how the site answers an address that does not exist.
- api: the app's own API calls: errors, leaked stack traces or secrets, answers without sign-in; also OpenAPI schema mismatches, GraphQL errors and introspection, endpoint failure rates, and WebSocket failures on the app's own host.
- api_access: every REST route called as each identity below its owner (signed out, other roles, wrong nonce). On by default for WordPress plugins.
- mobile, tablet: the same pages and checks again at phone or tablet size.
- console: only open the pages in scope and watch errors; no other check.
- flicker: content that goes blank while a click's requests are in flight. Opt-in, for scenario clicks.
Default when checks is not given: a11y, perf, layout, images, links, seo, security, i18n, visual, network, html, clicks, forms, keyboard, api.
Scenario steps (in your own scenarios, not in checks): expect_cookie, expect_storage, expect_no_console_errors, expect_download and mailbox (a local Mailpit or MailHog, set by mailbox_url).
Forms is dropped from the default unless approved (the reply says "PLAN: the forms check was left out").

Special values: checks=['scenarios'], ['none'] or [] run only the scenarios you gave, no audits. Aliases are
understood (accessibility, axe, contrast -> a11y; speed, performance -> perf; headers -> security; responsive -> layout;
tab, focus -> keyboard; 404 -> not_found; errors, js, network -> console). An unknown name is left out with a
"did you mean" and the rest run; if no name is known, nothing starts.
skip_checks=['forms', 'clicks'] removes checks after the defaults and the goal are worked out.

## Scope arguments (test_website and run_project)
- paths=['/checkout', '/cart']: exactly these pages; nothing else is opened. '/admin' also covers what is under it; '/orders/:id' is one level.
- checks=[...]: exactly these checks.
- selector='#cart': one component (CSS); accessibility, clicks and forms stay inside it.
- follow_links=true: also the pages those pages link to, inside the same paths.
- changed_files=['src/views/cart.php'] (git diff --name-only; needs project_path on test_website, or a connected
  project): pages those files lead to are tested first and new issues are split into "on the pages your change
  touches" and "elsewhere". If a file maps to no page (a layout), every page is tested.
- only_changed=true: only the changed pages. Today this narrows the run on run_project; on test_website without
  paths the whole site still runs, so name the pages in paths there.
- goal='accessibility on mobile': plain words mapped to checks without a model; with paths/checks it adds the checks it names.
- signin='skip' never signs in (pages behind sign-in are listed as not tested); signin='ask' asks when a page needs it.

```call
test_website(url='http://127.0.0.1:PORT', paths=['/about'], checks=['seo', 'a11y'])
```
```text
Run RUN_ID: PASSED in 4s. Scenarios: 1/1 passed. Pages: 1. [...]
SCOPE: only /about; checks: seo, a11y.
COVERAGE: 1 pages. SCOPE COMPLETE: every requested check ran on each.
STATE: done
New issues (worst first):
[low] seo: Page has no meta description (/about) #dd3941430579
NEXT: get_issue(issue_id='#...') for detail and screenshot; [...]
```

## Read the scope before you claim anything
- SCOPE line: what was asked. COVERAGE line: SCOPE COMPLETE or SCOPE INCOMPLETE.
- get_coverage(run_id='RUN_ID', only_gaps=true): per page, which checks did not run and why.
- list_untested(run_id='RUN_ID'): routes never opened: needs_signin, needs_params, not_reached, page_limit, excluded, error.
- NOT OPENED: a requested path was never opened, so the run says nothing about it.
- Not tested at all: the project's own unit tests, authorization between two accounts unless two roles are declared,
  business rules nobody wrote as a scenario, captchas, real payments. get_capabilities lists these.
