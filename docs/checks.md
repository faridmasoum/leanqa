# Checks

Everything on this page runs locally, without AI, unless it says otherwise. Each finding becomes an
**issue** with a severity, a kind, the page, a screenshot (the element is outlined when there is one)
and details. The same finding is reported once per run; repeats are counted in `occurrences`.

Severities, worst first: `critical`, `high`, `medium`, `low`, `info`.
**A run fails when a scenario fails or when at least one critical or high issue is found.** That is
also when `leanqa run` exits with code 1.

The "False positives?" column is an honest guess at how often a check can be wrong on a real site.
Heuristic checks are given low severities on purpose.

## On every page, all the time (passive monitor)

These listen to the browser while any scenario runs.

| Finding | Kind | Severity | False positives? |
|---|---|---|---|
| `console.error(...)` message (except "Failed to load resource", which the network check reports) | console | medium | Rare; some third-party scripts log errors you cannot fix. Before signing in, errors that only say the visitor is not authenticated become one `info` finding per site. |
| Uncaught JavaScript exception | console | high | Rare. |
| The tab crashed | console | critical | No. |
| Response with HTTP 5xx | network | high | No. |
| Image request with HTTP 4xx | image | medium | No. |
| HTTP 401 / 403 | network | low | Often expected (logged-out calls). Before signing in, one `info` finding per API; after signing in, one `medium` finding per API listing every refused endpoint, plus a notice. A section of the site that never accepted the session, or whose requests do not even carry the session's token while the rest do (a separate admin or partner panel), gets an `info` finding instead; so does a 403 for one resource where the session otherwise works. |
| HTTP 429 (or 503 with `Retry-After`) | (none) | | Not a defect: LeanQA waits as asked, slows down, opens the page again and raises one notice. |
| A dialog covers the page (install prompt, cookies, newsletter, ...) | overlay | info (medium for an error dialog) | Reported once per dialog; then closed with its harmless button (a labelled close button, or an icon-only X) on every page so the content underneath is tested. Unrecognised dialogs are asked to a text model, or become a notice. |
| HTTP 4xx for a page, script, stylesheet, XHR/fetch, font or media | network | medium | Rare. |
| HTTP 4xx for anything else | network | low | Rare. |
| A request that could not complete (DNS, refused, ...; cancelled navigations are ignored) | network | medium | Sometimes for blocked trackers. When the app's own address redirects to a host that does not answer (a web server dropping the port), the finding names the redirect. |
| HTTP 400 / 409 / 422 to values the form checks submitted on purpose | (none) | | Validation doing its job: the form checks judge the answer. |

## Page audits

Every page a scenario reaches (by navigation or by `crawl`) gets these audits, once per page; the
ones marked "per viewport" run again for each viewport. A project can limit them with its `audits`
setting, a `crawl` step with `audits: [...]`, or turn automatic audits off with `auto_audit: false`.

### `a11y`: accessibility (per viewport)

Runs the bundled [axe-core](https://github.com/dequelabs/axe-core) and reports every violation with the
affected elements, the WCAG tags and a link to the rule.

| axe impact | LeanQA severity |
|---|---|
| critical | high |
| serious | medium |
| moderate | low |
| minor | info |

False positives: rare; axe is designed to avoid them. It cannot find everything (automated tools
catch only part of accessibility problems).

### `layout`: responsive layout (per viewport)

| Finding | Severity | False positives? |
|---|---|---|
| The page is wider than the viewport by more than 2 px, so it scrolls sideways (lists the elements that stick out) | medium | Rare. |
| At least 3 tap targets (links, buttons, checkboxes, radios) smaller than 24×24 px, only checked when the viewport is 480 px wide or less; links inside running text are ignored | low | Possible (icons with generous padding around them). |

### `images` (per viewport)

| Finding | Severity | False positives? |
|---|---|---|
| Broken image (finished loading with no pixels) | medium | No. |
| Low-resolution image stretched (shown more than 1.6× and more than 80 px larger than the file) | low | Possible for intentionally soft images. |
| Distorted image (`object-fit: fill` and the shown aspect ratio differs from the file's by more than 12%) | medium | Rare. |
| Oversized image (file wider than 1600 px and more than 6× the shown area) | low | No, but it may be deliberate. |
| Blurry image: measured locally from edge sharpness (variance of an edge filter below 14) for up to 8 large images (at least 200×120 px shown) per page | low | **Yes.** Photos with soft backgrounds, gradients and illustrations can score low. |
| Heavy for its size: a file of 50 KB to 500 KB that costs more than 2 bytes per shown pixel (one issue per page listing the files; an animated GIF is left to its own rule) | low | Rare: a picture shown small that opens larger on a click. |
| Old format: a PNG, JPEG or GIF of 100 KB or more outside a `<picture>` | info | No; it is a note, not a defect. |
| Animated GIF of 200 KB or more (the file is fetched once to count its frames) | low | No. |
| No reserved space: no `width` and `height`, no `aspect-ratio`, no box of a fixed size, shown at 48 px or more; names the layout shift when the `perf` audit ran on the page | low | Possible when the layout reserves the room another way. |
| Lazy picture in the first screen, or chosen by the browser as the largest paint | low | No. |
| Eager picture of 30 KB or more that starts more than two screen heights down (a file the first screen also shows is not counted) | info | No; it is a note. |
| Text inside a picture with no text alternative (`alt`, `aria-label`, caption, a named link); needs the `leanqa[ocr]` extra, never asks a model; at most 6 pictures a page and 40 a run | low; medium when the picture is a link or button | Possible on photos of signs or products. |

If a vision model is configured (and the per-run limit of vision questions is not used up: 3 in
`minimal` mode, 15 in `full`), a locally suspected blurry image is shown to it: if the model says it
looks fine, nothing is reported; if it agrees, the issue becomes **medium** and says so. See
[ai.md](ai.md).

### `links`

Every link on the page to the same site is checked (HEAD, then GET when needed), at most 300 links
per run. Links to other sites are checked only if the project setting `check_external_links` is on.
Answers 401, 403 and 429 are treated as working.

| Finding | Internal link | External link |
|---|---|---|
| Server error (5xx) | high | low |
| Broken (4xx) | medium | low |
| Could not be reached | medium | low |

False positives: possible for sites that block automated requests.

### `seo`: document basics

| Finding | Severity |
|---|---|
| Empty `<title>` | medium |
| No `<meta name="viewport">` | medium |
| No meta description (reported once per site) | low |
| No `<h1>` | low |
| More than one `<h1>` | info |
| More than one `<link rel="canonical">` (search engines ignore all of them when they disagree) | low |
| No canonical link (not on a page marked `noindex`) | low |
| Canonical link points to another host (a copied production or template address) | medium; info on a local address |
| Open Graph tags missing: `og:title`, `og:description` or `og:image` (not on a `noindex` page) | low |
| `hreflang` value that is not a language tag (`en`, `en-GB`, `zh-Hant`, `x-default`) | low |
| `hreflang` list that does not include the page itself | low |
| Structured data (JSON-LD) block that does not parse as JSON (reported once per page, with the parser's message) | low |
| Page linked from the site's navigation that is marked `noindex` (right for a cart or an account area, wrong for a page meant to be found) | info |
| `robots.txt` is missing | info |
| `robots.txt` blocks the whole site (`Disallow: /` for every crawler) | medium; info on a local address |
| A sitemap that `robots.txt` declares cannot be read (not XML, not a `urlset` or `sitemapindex`, or an error answer) | low; info on a local address |
| `sitemap.xml` is missing (not declared in `robots.txt`) | info |

On a local address, the findings that only matter once the site is public are not filed: a missing canonical link,
missing Open Graph tags, a missing `robots.txt` and a missing `sitemap.xml`. They are recorded as coverage status
`deferred`, and `get_coverage` shows them as "left for the deployed site". A file that exists but is wrong (a
`robots.txt` that blocks the site, a broken sitemap, a canonical on another host) is still reported, at info.
Pages behind a sign-in screen are not judged for canonical, social cards, language alternates or indexing, since
search engines never see them, unless the project setting `seo_behind_signin` is on. A page marked `noindex` is not
judged for canonical or Open Graph either.

### `security`

| Finding | Severity | Notes |
|---|---|---|
| Missing security headers: Content-Security-Policy, X-Frame-Options or CSP `frame-ancestors`, `X-Content-Type-Options: nosniff`, and Strict-Transport-Security on HTTPS | info on local addresses, low otherwise | Reported once per site. |
| `Server` / `X-Powered-By` headers reveal a version number | info | Not reported for local addresses. |
| `http://` resources on an HTTPS page (mixed content) | medium | |
| Password field on a page without HTTPS | high | Not reported for local addresses. |
| Cookies that look like sessions (`sess`, `token`, `auth`, `sid`, `jwt` in the name) without `Secure` or `HttpOnly`, on HTTPS | medium | Possible: a name match is a guess. |
| Development or debug controls visible to everyone (`[DEV] …`, `QA …`, "debug", "skip login", "without login") | low on local addresses, medium otherwise | Possible when a label merely mentions debugging. LeanQA never clicks these controls: a QA panel can move the account to another state. |
| Recommended headers not set, listed together: `Referrer-Policy`, `Permissions-Policy`, `Cross-Origin-Resource-Policy`, and `Cross-Origin-Opener-Policy` on a page with a sign-in form. This is separate from the missing-headers row above | info; low when `Cross-Origin-Opener-Policy` is the missing one on a sign-in page | Not filed on a local address; coverage says "left for the deployed site". |
| `Referrer-Policy: unsafe-url`: the whole address, query string included, goes to every site a visitor follows a link to | low | Rare. |
| Weak Content-Security-Policy values: `'unsafe-inline'` without a nonce or hash (medium); no `script-src` or `default-src`, `'unsafe-eval'`, or a host or `data:` allowed for scripts (low); no `object-src` or `base-uri` (info). The worst one decides the severity of the single issue | medium, low or info | Rare. |
| Cookies without `SameSite` | low for a cookie that looks like a session, info for others | Browsers apply Lax anyway. |
| `SameSite=None` cookies without `Secure` (browsers drop them) | medium for a session-looking cookie, low for others | No. |
| CORS answers a foreign origin with that origin and `Access-Control-Allow-Credentials: true` (any site can read logged-in answers) | medium | Rare; the probe uses an origin that does not exist. |
| CORS `Access-Control-Allow-Origin: *` together with `Access-Control-Allow-Credentials: true` | low | A wrong setting that browsers refuse, not yet a hole. |
| Scripts or stylesheets from another origin with no `integrity` hash (known vendors whose files change on purpose are skipped) | low when a script lacks it; info when only stylesheets do | Rare for a file the site serves itself; a vendor's file that changes on purpose is skipped. |
| A link with `target="_blank"` and no `rel="noopener"` or `rel="noreferrer"` | low | Modern browsers already imply noopener; this matters for older ones. |

"Local" means `localhost`, `127.0.0.1`, `0.0.0.0`, `::1`, `host.docker.internal` and `*.local`.
These checks look at what the browser sees; they are not a penetration test.

#### Files that must not be served

After the page checks, LeanQA asks the project's own host for a short list of files, once per run. These are plain
GETs with no cookies, never sent to another host, and no redirect is followed. A finding needs the body to really be
that file; a site that answers 200 with its own page for any address (a soft 404) stays clean. The report names the
variables of a `.env` file and the sections of the others, never their values, and nothing else from the file is
kept. Unlike the header rule, these are also filed on a local address, with a note to check the production server.

| File | Severity |
|---|---|
| `/.env`, `/.env.bak` (variables and passwords) | high |
| `/index.php.bak` (the source of a PHP file, which the server hands out instead of running) | high |
| `/.git/config` (a reachable `.git` folder lets anyone download the source and its history) | medium |
| `/server-status` (requests being served, with client addresses) | medium |
| `/phpinfo.php` (PHP version, modules, paths and environment) | medium |
| `/.git/HEAD` (shows that the `.git` folder is served) | low |
| `/.DS_Store` (a macOS folder index, listing names that were never linked) | low |

### `i18n`: text quality

| Finding | Severity | False positives? |
|---|---|---|
| Most of the text (over 60% of the letters, with more than 40 letters) is in a right-to-left script but the page direction is not `rtl` | medium | Rare. |
| Garbled characters from a wrong encoding (mojibake such as `Ã©`, `â€™`, `�`) | medium | Rare. |
| Unrendered template text: `{{ ... }}`, `${...}`, `%(name)s`, `[object Object]`, a lone `undefined` or `NaN` | medium | Possible on pages that document template syntax. |

### `html`: markup the server sends (once per page)

Reads the page's source as the server sends it: the page's own address is fetched again with the browser's session,
so the repairs a browser makes silently (closing a tag nobody closed, dropping a second `id`, guessing the encoding)
show up here, while the live page looks fine. The audit makes no other request. Only pages on the project's own
address are read; a document served as XML is skipped; the first 2,000,000 characters are parsed. One finding per
rule and page, with up to 5 examples and their line numbers. Every severity is low or info on purpose: nothing here
breaks a page for its visitors today.

| Rule | Flagged when | Severity | False positives? |
|---|---|---|---|
| Duplicate id values | an `id` is used more than once (inside a `<template>` the ids are inert and not counted) | low | Rare. |
| No doctype | the document does not start with `<!doctype html>`, so browsers use quirks mode | low | Rare. |
| No lang | the `html` element has no `lang` attribute (left to the `a11y` audit, which reports it as `html-has-lang`, when that audit ran on the page) | low | No. |
| No charset | no `<meta charset>`, no http-equiv Content-Type with a charset, and no charset in the Content-Type header | low | No. |
| Misnested or stray tags | an end tag comes out of order, or closes an element that was never opened | low | Rare. |
| Unclosed elements | an element that needs an end tag has none (the end tags HTML lets an author leave out, such as `p`, `li`, `td`, `tr` and `option`, are not reported) | low | Rare. |
| Deprecated elements | `center`, `font`, `marquee`, `blink`, `frame`, `frameset`, `big`, `strike`, `tt` or `acronym` | info | No. |

Inside `<svg>` and `<math>` a self-closing tag really closes the element; in HTML a `/` on a tag is ignored, as in
browsers. A page whose source cannot be fetched (a server error, an address that is not the project's own, a
request that is refused as unsafe) is not audited, and the log says why.

### `perf`: loading performance (once per page)

Measured in the browser on the real page.

| Metric | low | medium |
|---|---|---|
| Largest contentful paint | over 2.5 s | over 4 s |
| Cumulative layout shift | over 0.1 | over 0.25 |
| Time to first byte | over 800 ms | over 1800 ms |
| First contentful paint | over 1.8 s | over 3 s |
| Total blocking time (long tasks after the first paint, each counted above 50 ms) | over 200 ms | over 600 ms |
| Interaction to next paint (approximated; only when something was clicked or typed on the page) | over 200 ms | over 500 ms |
| Data transferred | over 2.5 MB | over 5 MB (the largest resources are listed) |

Two more findings: a single long task over 250 ms is **low** when the total blocking time was not already filed
(one cause, one issue), and a JavaScript heap over 100 MB is **info** (a fact, not a defect). Every value is
`null` when the browser does not give it: a page nobody clicked has no interaction measure (`inp` is `null`, not
0). The stored metrics hold `fcp`, `long_tasks`, `long_task_max`, `tbt`, `inp` and `js_heap_mb` next to the
older ones.

False positives: the numbers depend on the machine and the network the test runs on.

A timing is filed only after it was measured again: the page's timings are measured twice more, each on a fresh
page, and the median decides. The interaction measure is the exception: a fresh load has no click, so its one
measure stands. The issue lists its samples (`details.samples`). Page weight is not a timing and is
filed from one measurement. Every run records the machine's load (`summary.host`: `load_start`, `load_max`,
`load_end`, `cpus`, `busy`). When the load per CPU is above 1.5, timing issues are filed as `info`, a notice
`busy-host` says so, and the report has a line starting `HOST:`. On systems without a load average (Windows)
`summary.host` is absent. A development server (php -S, Werkzeug, uvicorn, Vite, ...) also makes server response,
paint, blocking and interaction timings `info`.

#### Budgets

A project can set its own limits in `leanqa.yml` (`budgets`, see the project file reference): `lcp_ms`, `fcp_ms`,
`inp_ms`, `tbt_ms`, `cls`, `ttfb_ms`, `transfer_kb`, `requests` and `js_kb` (bytes of script on the wire, read from the
run's request log; not judged, with a line in the run log and a notice, when `capture_network` is off). `paths` sets
other limits for pages whose path matches a glob (`"/checkout*"`). A value over its budget is a **medium** issue
titled "Over the LCP budget" (one title per metric) that names the value, the budget and where it comes from. A
budget replaces the built-in threshold for that metric on that page, whether it passes or not: one metric, one
finding. Budgeted timings are measured again and judged on the median, and are `info` on a busy machine or a
development server, like the built-in ones; page weight, request count and `js_kb` are not timings. An unknown key
under `budgets` is refused with the list of valid keys.

### `network`: how the page is sent (once per page)

Read from the run's request log (`capture_network`: `off | summary | full`, default `summary`; `full` also writes
`network.har` into the run's artifact folder). The audit makes no request and reads no body. It looks at the
requests of the page it audits, from its last navigation on, and files at most one issue per rule and page, listing up
to 8 requests and the total. These are improvements, not defects: severities stay low. With `capture_network: off`
the audit files nothing and the coverage says "capture_network is off". Blocked and failed requests and answers of 400
or more are left to the passive monitor.

| Rule | Flagged when | Severity |
|---|---|---|
| Uncompressed text | own-host answers with status 200 and no `Content-Encoding`, of type document, stylesheet, script, fetch or xhr or with an html, css, javascript, json, xml, svg or plain content type, of at least 2 KB (size unknown: not flagged) | low; medium when the total is 100 KB or more; info on a development server |
| Static files without caching | own-host stylesheet, script, image, font or media answers with status 200 and no `Cache-Control`, no `ETag` and no `Last-Modified`, or with `Cache-Control: no-store` (`max-age`, `immutable`, an ETag or a `Last-Modified` date is fine) | low; info on a development server |
| Slow requests | own-host requests (not the page's own document, which `perf` measures) whose time to first byte is 1000 ms or more (known timings only) | low; medium at 3000 ms or more; info while the machine is busy |
| Redirect chains | a request reached through 2 or more redirects in a row, or the page's own document reached through 2 or more (one redirect is normal) | low |
| The same request repeatedly | the same GET to the same own-host address (query included), not a document, 3 or more times by one page (twice can be a preload plus a use) | low |
| Heavy images | an image of 500 KB or more on the wire (`response_bytes`) | low; medium at 1.5 MB or more |
| Too much third-party | requests to other hosts are more than 50% of the page's transferred bytes and more than 500 KB | info |
| Old protocol | 20 or more own-host requests, all over HTTP/1.1, on an https page that is not a local address or development server | info |

A development server (a local address with a Python, PHP, Werkzeug, Vite, webpack, uvicorn or Express signature) does
not compress, cache or multiplex on purpose: its compression, caching and protocol findings are `info`. Third-party
weight and the protocol are the site's setup: with a declared `scope` they get the origin `site`, as `perf` and the
security headers do. The same finding on the same page has the same fingerprint in every run.

### `visual`: visual regression (per viewport)

The first time a page is seen at a viewport (signed in and signed out count as different pages), its screenshot
is stored as the baseline (in
`~/.leanqa/baselines/`). On later runs, if more than 3% of the pixels changed noticeably (project
setting `visual_threshold`, default `0.03`), LeanQA reports it with the baseline, the new screenshot
and a picture with the changes in red: **low**, or **medium** above 25% changed. If the change is
intended, accept the new screenshot as the baseline from the issue in the panel (`POST /api/issues/{id}/accept-baseline`).
While a dialog covers the page (an install prompt, a confirmation), no baseline is stored and nothing is compared:
neither would show the page.
False positives: likely on pages with changing content (dates, carousels, ads).

### Vision review (only in `full` AI mode, with a vision model)

One screenshot per page and viewport, up to 15 per run, is shown to the vision model, which is asked
for visible defects only (overlapping or cut-off text, broken layout, unreadable contrast, placeholder
text, wrong images). Each reported problem becomes a `visual` issue (low, medium or high, as the model
says) marked "verify by eye". **Expect false positives**: it is a model's opinion.

## Smart scenarios (behaviour checks)

These are the built-in scenarios a project starts with. They can also be used as steps in your own
scenarios (see [scenarios.md](scenarios.md)).

| Scenario | Step | What it does |
|---|---|---|
| Explore every page and audit it | `crawl` (25 pages, depth 3) | Visits the site, runs all page audits and clicks each control once (see below). |
| Phone layout | `crawl` at 390×844 (12 pages) | Layout, accessibility, images, visual. |
| Tablet layout | `crawl` at 820×1180 (8 pages) | Layout, visual. |
| Forms survive bad input | `fuzz_forms` (8 forms) | See below. |
| Keyboard-only navigation | `keyboard_nav` | See below. |
| Unknown address handling | `not_found` | See below. |
| Slow connection | `slow_network` | See below. |
| Back, forward and reload | `nav_resilience` | See below. |

A page that cannot be opened during a crawl is reported as **high** (network).

### Clicking controls (`crawl` with `interact`)

Each button, tab and menu item is clicked once (destructive ones, controls of developer tools such as a QA
panel, and without `approve_side_effects` the write buttons below, never). What it did is noted: opened a page, a dialog, a new tab, changed the page, scrolled, handed
something to the browser (share sheet, clipboard, a new window), or nothing.

| Finding | Kind | Severity | Not reported when |
|---|---|---|---|
| «…» does nothing when clicked | interaction | low | The control had faded out or let clicks through at that moment (a back-to-top button at the top), it is "Home" on the home page, it names the page already open (its title or heading), or it is styled as the current item of its menu. |
| «…» cannot be clicked: something covers it | interaction | low | |
| A dialog cannot be closed (neither Escape, nor a close button, nor a click outside) | interaction | medium | The dialog was finished through its own main button. A close button is a labelled one or an icon-only X; a "later" inside a sentence (a card's text) is never taken for one. |

Without `approve_side_effects` (and without a yes to the forms permission, in the run, before it, or in
`leanqa.yml`), a button whose label says it changes data in one click (Mark done, Dismiss, Approve, Reject, Send,
Review, Save, Publish, Archive, Assign, Move, Confirm, Apply, Submit and similar) is not clicked. A POST, PUT,
PATCH or DELETE that one of these clicks starts is held back in the browser; sign-ins, analytics beacons and
writes the page sends by themselves while loading pass. Steps of a scenario the caller wrote run as written; in a
scenario a model wrote, a click on such a button is skipped. The summary lists them (`summary.writes.left_alone`:
the buttons set aside; `summary.writes.blocked`: method, path and control), the report has a line starting
`WRITES HELD BACK:`, and a notice `writes-not-approved` names the labels. The rule for destructive controls is
separate and unchanged.

### Forms (`fuzz_forms`)

Submits data into your app, so LeanQA **asks for permission first** (unless pre-approved). Forms whose
button or action looks destructive (delete, remove, destroy, pay, purchase, checkout, place order,
unsubscribe, deactivate, cancel account, and a few translations) are **skipped** unless the project
setting `allow_destructive` is on. The same form repeated on several pages is tested once. Without `approve_side_effects`, this check is not planned
unless the caller names it (`checks` with `forms`, or "forms" in the goal, which makes LeanQA ask first as
before); the plan note says so. A `forms.submit` declaration in `leanqa.yml` counts as approval.

| Attempt | Finding | Kind | Severity | False positives? |
|---|---|---|---|---|
| Submit with every field empty | Sent a request and showed no validation message | form | low | **Possible** if the server validates and the message looks unusual. Not reported when the project's validation rules make every field optional. |
| `not-an-email` in email-like fields, 5000 characters in text fields | An invalid email address was accepted without an error | form | medium | **Possible**, same reason. |
| Script-injection payload plus international text (Latin, Chinese, Arabic, Persian, Hebrew, emoji, full-width) | The injected markup ran on the page (XSS) | security | critical | No: the payload's code actually ran. |
| Valid values, then a double click on the button | Two identical POST/PUT/PATCH requests were sent | form | low | Rare. |

Values are written for the app's language (the page's `lang`, or the script its text is in: a Persian
app gets Persian names, `09…` mobile numbers, national ids with a valid check digit, 10-digit postal
codes) and fit each field's rules: `type`, `min`/`max`/`step`, `minlength`/`maxlength`, `pattern`
(satisfied with a regex generator) and the validation rules read from the project's code (Laravel form
requests, zod schemas: `digits:6`, `in:a,b`, `regex:`, `min`/`max`), matched by the field's `name` or, for
fields without one, by what the field means (a "Display name" field and a `nickname` rule). Values the project's own tests send
for a field are used when they fit. Then, for each rule a field states, one value that breaks exactly
that rule is sent with every other field valid (empty when required, one below the minimum and one above
the maximum, a digit short, letters in a digits-only field, outside the allowed choices, not matching
the format, an email without `@`, a phone that is too short, a national id with a wrong check digit),
up to 12 per form:

| Finding | Kind | Severity |
|---|---|---|
| The form sent a value that breaks a stated rule without any error | form | medium |
| The form refused it but said nothing about why | form | low |
| The error message is not tied to the field (`aria-describedby`, `role=alert`) | a11y | low |

### Buttons that wait (dialogs, steps, forms)

A main button that is disabled until something is done (read a text to the end, tick every item, add an
entry, answer the question, play an audio) is not a dead end. LeanQA tries what a person would, cheapest
first, and looks after each action whether the button became usable: fill the fields with valid values,
press Enter or the field's *Add* button, choose options (a radio, a checkbox, then all checkboxes, a
select, chips), scroll every scrollable area to its end, play media to the end, then click the other
items in the box (never close or destructive controls). A box whose clock is running (an audio lesson
simulated with a timer, a countdown: a time readout or progress bar that advances) is started if needed, set
to its fastest speed and waited for, at most 150 seconds. A checklist shown read-only after it was done (all
its items disabled alike) has no button waiting. When the button works, it is pressed (with the
form permission) and the next step of the box is followed; what worked is logged and remembered for the
project. On a page whose main button waits (a profile step that needs a nickname, a list of reasons), the
fields and options next to it are filled and chosen first, never navigation. A page whose main button waits for
all its items (every mission of a step) gets each item opened and completed, then the button pressed, so the
pages behind it are tested too. A button that sends a code, deletes, pays or signs out is never pressed.

| Finding | Kind | Severity |
|---|---|---|
| «…» never becomes usable (with everything that was tried) | interaction | medium |

"No validation message" means: no field marked invalid by the browser and no visible element that looks
like an error message (`role=alert`, classes containing `error`, `invalid-feedback`, ...).

### Keyboard (`keyboard_nav`)

Presses Tab up to 40 times from the top of the page. A page with fewer than two focusable elements has no Tab
order to check: the coverage says so. When `checks` names `keyboard` next to given scenarios, one added scenario
(“Requested checks (keyboard)”) runs it on the requested pages, since scenario steps never run it themselves.

| Finding | Kind | Severity | False positives? |
|---|---|---|---|
| Tab never reaches any interactive element | a11y | high | Rare. |
| Focus cycles between 2 or fewer elements although the page has more than 4 | a11y | medium | Possible with intentional dialogs. |
| More than half of the focused elements show no focus indicator | a11y | low | **Possible**: custom indicators are hard to detect. |

### Unknown address (`not_found`)

Opens `/leanqa-missing-<random>`.

| Finding | Kind | Severity |
|---|---|---|
| The server answers 5xx | network | high |
| A blank page | layout | medium |
| HTTP 200 and no "not found" wording (a soft 404; wording is recognised in English, Persian, French, Spanish, German) | seo | low |

Single-page apps that answer 200 for every path but show a proper message are fine as long as the
message contains one of the recognised phrases; otherwise this is a false positive.

### Slow connection (`slow_network`)

Emulates about 400 kbit/s with 400 ms latency and the cache off. If nothing at all (no text, image,
SVG, canvas or loading indicator) is visible 5 seconds after navigation: **medium** (perf).

### Back, forward, reload (`nav_resilience`)

Goes to page A, then page B, then Back, Forward and Reload.

| Finding | Kind | Severity |
|---|---|---|
| Back does not return to page A | network | medium |
| The page is blank after Back | layout | medium |
| The page is blank after a reload | layout | medium |

JavaScript errors during these steps are reported by the passive monitor.

### Links that only work one way

Pages are opened by clicking the link that leads there (setting `click_links`). That finds two defects
an address alone cannot:

| Finding | Kind | Severity |
|---|---|---|
| A link does nothing when clicked, yet its address opens (a click handler that never navigates) | interaction | medium |
| A page opens when its link is clicked, but the server answers 404 for its address: a reload, a bookmark or a shared link fails (no history-API fallback) | link | medium |

### Content that goes blank during a click (`flicker`, opt-in)

Asked for by name only (`checks: [scenarios, flicker]`). Around every scenario click, the innermost headings,
status lines (`role=status`, `aria-live`) and progress bars that show text are sampled each frame until the click's
requests settle.

| Finding | Kind | Severity | False positives? |
|---|---|---|---|
| A heading or status line was blank for 100 ms or more, then showed text again (the same or the next) | interaction | low | Possible for an intended loading state; it is still what people see. |

A click that leads to another page ends the check. What it cannot see (an image or a colour that changes) needs
`ask_vision`.

## Conditions (`throttle`, `offline`)

How the app behaves on a slow phone, on a bad connection and with none. Neither is in the default checks: name
`offline` in `checks`, ask for it in the goal ("does it work offline", "service worker", "connection drops"), or
use the steps below. They need Chromium for the slowdowns; `offline` works on any engine.

### `throttle`: slower network and CPU for the rest of a scenario

A step, not a check. It changes the conditions until the next `throttle` step or the end of the scenario, when
everything is put back (also when a step failed).

```yaml
- throttle: slow-3g                       # slow-3g | fast-3g | slow-4g | offline | none
- throttle: {network: slow-4g, cpu: 4}    # cpu: how many times slower than this machine, 1 to 20
- throttle: {latency_ms: 300, down_kbps: 800, up_kbps: 300, cpu: 6}   # your own numbers
```

| Preset | Latency | Down | Up |
|---|---|---|---|
| `slow-3g` | 400 ms | 400 kbit/s | 400 kbit/s |
| `fast-3g` | 150 ms | 1.6 Mbit/s | 750 kbit/s |
| `slow-4g` | 60 ms | 4 Mbit/s | 3 Mbit/s |
| `offline` | no connection | | |

The numbers follow the values the browsers' developer tools use for the same names. An unknown preset, or a `cpu`
outside 1 to 20, is refused when the scenario is read. A `throttle` step replaces the earlier one (`{cpu: 6}` after
`slow-3g` leaves the network unthrottled). While throttled, timings (LCP, load times) are not comparable with an
unthrottled run; the run records the conditions (`{network, cpu}`) so the perf audit can say so.

### Works offline (`offline`)

Step `offline: [/pricing]` (no list: the open page), or `checks: [offline]`. For each page:

1. The page is loaded, then the connection is cut and the page is reloaded.
   - A service worker controls the page and it shows content: passes (the log says "works offline").
   - The browser shows its own error page and the app has no service worker: this is normal for most sites, so it
     is reported as **info** only: "The page does not work offline", with a line on what an offline fallback is.
2. Back online and loaded again, the first control a click can safely use (the controls the click exploration
   uses; never one whose label changes data, a submit, a dialog opener or a link away) is clicked with the connection
   cut, and LeanQA waits two seconds.

| Finding | Kind | Severity | False positives? |
|---|---|---|---|
| The page does not work offline | network | info | No: it describes what happened |
| The page breaks when the connection drops (an uncaught error, or a blank main area, after the click) | network | low | A page that fails loudly on purpose, rare. A visible message ("You are offline") passes. |

A page with no safe control skips the second half; the coverage says why (`offline:in-page`). The connection is
always put back, also when the check fails.

## Code weight (`unused_code`, `memory`)

Both read what Chromium knows (the DevTools protocol), so on another browser they are skipped with "not measurable
on this browser" and file nothing. Neither is in the default checks: name them in `checks`, in the goal ("unused
code", "bundle size", "memory leak"), or use the steps.

### Code a page does not use (`unused_code`)

Step `unused_code: [/, /shop]` (no list: the open page). Each page is loaded with code coverage on, the network is
waited for, and the page is scrolled once to the bottom so lazy code runs. For every script and style sheet
the page loads from a file, LeanQA counts how many characters ran (for scripts: the function and block ranges V8
reports, the innermost range deciding; for CSS: the rules some element matched). Only files on the page's own host
count towards a finding; other hosts are listed apart in the details (`other_hosts`).

| Finding | Kind | Severity |
|---|---|---|
| N KB of JavaScript is loaded but not used on this page: at least 150 KB unused and at least half of the page's own JavaScript | perf | low, medium from 500 KB |
| N KB of CSS is loaded but not used on this page: at least 50 KB unused and at least 60% of the page's own CSS | perf | low |

The details list up to 8 files, worst first, with total, unused and unused percent. The run summary has
`code_weight` per page (`{js: {total, unused}, css: {total, unused}}`, own files). False positives: code that a
click, a route change or a later visit needs counts as unused, because only the load and one scroll are watched.
Inline scripts and styles are not weighed.

### Memory over repeated visits (`memory`)

Step `memory: {path: /list, rounds: 5}` (rounds 1 to 10, default 5; no path: the open page). The page is opened,
a garbage collection is forced and the JavaScript heap is read; then, `rounds` times, the page is left for the
start page and opened again by address (no clicks, no forms), with a garbage collection and a reading each time.
`mode: spa` stays in one document instead: each visit is a click on the first safe control of the page, which a
single-page app answers by redrawing a view. DOM nodes and event listeners are read as well.

| Finding | Kind | Severity |
|---|---|---|
| Memory grows each time the page is opened (N MB after R visits): from the first to the last reading the heap grew at least 10 MB and at least 50%, and rose (by more than 1 MB) in most of the visits | perf | low, medium from 50 MB |

A single-page app that keeps state on purpose (a cache, a store filled once) grows once and stays level: that is
why a single jump is not enough, and the heap must keep rising. The readings (`heap_mb`, `dom_nodes`,
`event_listeners`, one per visit) are in the issue's details and, for every page measured, in the run summary under
`memory`. False positives: an app that fills a cache on each of its first few visits, and a page whose
first visits warm up code (try more `rounds`).

## Console errors (`console`)

Console errors, uncaught exceptions and failed requests are watched on every page opened by every run (the table
at the top). `console` can be named in `checks` to open the pages in scope and run nothing else; its coverage is
each page opened.

## The app's API (`api`, on by default)

Every same-origin XHR / fetch answer the pages receive is read; nothing extra is sent, except where noted.
Project setting `check_api: false` turns it off.

| Finding | Kind | Severity | Notes |
|---|---|---|---|
| A stack trace, SQL error or server file path in an answer | security | medium | Any status. |
| Secret fields in a JSON answer (`password`, `password_hash`, `salt`, `private_key`, `client_secret`, `card_number`, `cvv`, `ssn`, ...) | security | high | Only non-empty string values. |
| An answer that says it is JSON but cannot be parsed | network | medium | |
| An error reported with HTTP 2xx (`{"success": false}`, `{"error": ...}`) | network | low | |
| A call slower than 3 s (8 s) | perf | low (medium) | Not while the app is rate-limiting the test. Measured again before it is filed: a GET is replayed twice and the median decides, with the samples in `details.samples`; a POST, PUT, PATCH or DELETE is never sent again and is marked "measured once". |
| The signed-in account's data served without a session | security | high | A GET made while signed in is repeated with no cookie and no `Authorization` header; reported only when the anonymous answer still contains the account's identifier, so public data is never reported. At most 15 per run. |
| A write endpoint crashes on a malformed body | network | high | Only with consent to submit test data: a syntactically broken JSON body (which cannot create anything) is sent to each POST / PUT / PATCH endpoint the pages used; a 5xx instead of 400 is reported. At most 10 per run. |

When the app serves an OpenAPI / Swagger description (`/openapi.json`, `/swagger.json`, `/v3/api-docs`,
...), documented endpoints that no opened page called are listed in the coverage as not tested.

## Backend: API schema, GraphQL, endpoint failures, WebSocket

These read the same calls the pages make (see "The app's API" above) and, for the schema rules, the app's OpenAPI
description. Nothing is sent beyond what the `api` rules already allow. The findings are filed under the `network`
kind, except introspection, which is `security`.

| Finding | Kind | Severity | Notes |
|---|---|---|---|
| An observed JSON answer does not match the schema its OpenAPI description gives for that operation: `API answer does not match its OpenAPI schema: METHOD /path` | network | low | Checked with `jsonschema` against a sample of the answers kept during the run. Only the description the app serves (`/openapi.json`, `/swagger.json`, `/v3/api-docs`, ...) is used. |
| GraphQL reports an error inside an HTTP 200 answer (an `errors` list) | network | low | The same as any other error sent with status 200: a client that checks only the status misses it. |
| GraphQL introspection is open: the schema can be read by anyone | security | low on a public host; info on a local or private host | One GET with `?query=` per GraphQL endpoint. A POST is sent only when side effects were approved, the same rule as every other non-GET request. |
| An endpoint answers a server error in many of its calls, and succeeds in the others: `API endpoint fails in many calls: METHOD /path` | network | medium at 50% or more of calls with 5xx; low at 30% or more | From 5 calls. An endpoint that never succeeds is already reported as its own 5xx and is not filed twice. Looks like a dependency that times out, a race, or one bad instance behind a load balancer. |
| A WebSocket cannot connect (`WebSocket cannot connect: URL`) | network | medium | Refused handshake, wrong address or a connection error, on the app's own host. |
| A WebSocket closes abnormally (`WebSocket closes abnormally: URL`) | network | medium for code 1011 (the server failed); low for the other abnormal codes | Codes 1002, 1003, 1006 (connection lost without a close frame), 1007, 1008, 1009, 1010, 1012 to 1015. Normal closes (1000, 1001, 1005) and the app's own codes (4000 to 4999) are not judged. |
| A WebSocket sends an error frame (`WebSocket sends an error message: URL`) | network | low | JSON with `type: "error"`, or a non-empty `error` or `errors` field. An error message can also be how the app tells a user about bad input, hence low. |

Only WebSockets on the app's own host are judged. The browser does not show the close code to Playwright, so a small
script installed before the page's own scripts records it; a socket opened before that, or by a worker, is not
judged and the log says so.

The run summary has an endpoint table under `api.endpoint_table`: per method and path template, the number of calls,
5xx and 4xx answers, and median and 95th-percentile times in milliseconds, slowest first. The scenario steps
`expect_cookie`, `expect_storage`, `expect_no_console_errors`, `expect_download` and `mailbox` are documented in
[scenarios.md](scenarios.md).

## Coverage

Every check records, per page, whether it ran or why it did not (a limit was reached, a permission was
denied, the page was blank, a load timing cannot be measured after a client-side route change, ...).
`get_coverage(run_id)` (MCP) lists it; the run report ends with `SCOPE COMPLETE` or `SCOPE INCOMPLETE`.
A check named in `checks` that ran on no page at all is named first, with its reason (its own skips, a step that
was never reached, page audits turned off with `auto_audit: false`): "keyboard did not run on any page (...)".
An unknown name in `checks` is left out with the closest known one ("did you mean keyboard?") and the others run;
only when no name is known does nothing start.

## Scenario results

| Finding | Kind | Severity |
|---|---|---|
| A step of a scenario failed (with a screenshot of the moment) | assertion | high; medium when the scenario cannot run as written (`details.cause: scenario`) or the address did not answer twice behind a gateway or tunnel (`details.cause: environment`) |
| A scenario could not run (for example its setup steps failed) | assertion | high |
| A target was found only by healing ("Test target changed") | locator | low |
| An `ask_vision` question was answered "no" | the step fails | (assertion, high) |

A failed check that a model wrote, in a journey LeanQA planned from a goal, is filed as an unverified expectation,
not an app defect, unless the same check has held before (see [scenarios.md](scenarios.md)).
