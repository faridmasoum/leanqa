# Looking inside a page: inspect_page and get_artifact

inspect_page is one read-only look at one address, with what a browser's developer tools show. It clicks nothing
and submits nothing. Use it to understand a page before you write a scenario, to read the markup or the requests
behind a defect, or to answer "what does this page load". To find defects, use test_website.

```call
inspect_page(url='http://127.0.0.1:PORT/products')
```
```text
Run RUN_ID: page inspected. While opening it the run met 4 issue(s): list_issues(run_id='RUN_ID').
INSPECTED http://127.0.0.1:PORT/products (desktop)
TITLE: “Products” · lang en · UTF-8 · doctype html
PAGE: 19 nodes, 0 forms, 0 inputs, 0 buttons, 6 links, 0 images, 1 scripts, 0 stylesheets, 0 iframes
HEADINGS: h1 “Products”
SPEED: first byte 5 ms, largest paint 24 ms, layout shift 0, load 11 ms, 3 requests, 2 KB
NETWORK (whole run): 10 requests, 8 failed, 9 KB; this page: 10 requests, 9 KB; slowest: /products 33 ms, /api/items 20 ms, [...]
CONSOLE: 1 error, 2 pageerror; first error: Failed to load resource: the server responded with a status of 500 [...]
COOKIES (names and flags, never values): none
FILES, read with get_artifact(run_id='RUN_ID', name='NAME'): console.jsonl (714 B), inspect-ID.html (1 KB), inspect-ID.txt (121 B), inspect-ID.aria.yml (365 B), inspect-ID.jpg (21 KB), inspect-ID.json (1 KB), network.jsonl (5 KB), network.har (7 KB)
```
A page whose script throws is inspected all the same. Cookie and storage values are never read, only names, flags
and sizes. NETWORK counts the whole run: opening the site makes a few requests of LeanQA's own before the page.
If the reply says STATE: running, call wait_run, then get_artifact(run_id='RUN_ID').

## Options
- parts=['text', 'perf']: save only these. The parts: html (cleaned markup), text (what a person can read),
  outline (the accessibility tree, the cheapest way to see the page's structure), perf, storage, screenshot.
- signin='skip' never signs in; secrets={'PASSWORD': '...'} as in test_website when the page is behind a sign-in.

## The files
| File | Holds | Read by |
|---|---|---|
| inspect-ID.json | every fact above, and speed, cookies, storage as data | characters |
| inspect-ID.aria.yml | the accessibility outline: roles, names, headings, links | lines |
| inspect-ID.txt | the visible text | lines |
| inspect-ID.html | the markup; password and token fields emptied, long inline scripts left out | characters |
| inspect-ID.jpg | the screenshot | comes back as an image |
| network.jsonl | one request per line: status, type, sizes, timing phases, cache and encoding headers | lines |
| network.har | the same as HAR 1.2, for a HAR viewer | characters |
| console.jsonl | every console message and uncaught error: level, text, page, file:line | lines |

## get_artifact
Any run's files, not only an inspection's: every run keeps network.jsonl, console.jsonl (errors), screenshots, and
the markup of a page where a step failed or an issue was filed (get_issue shows it as "HTML file:").
```call
get_artifact(run_id='RUN_ID')
```
```text
Run RUN_ID saved 11 file(s). Read one with get_artifact(run_id='RUN_ID', name='NAME'):
- console.jsonl (714 B): console messages and uncaught errors, one JSON object per line
- inspect-ID.jpg (21 KB): screenshot (returned as an image)
[...]
```
Lines (jsonl, txt, yml): offset and limit count lines, 80 by default. query keeps the lines that contain it.
```call
get_artifact(run_id='RUN_ID', name='network.jsonl', query='/api/', limit=20)
```
```text
network.jsonl: lines 1-1 of 1 that contain “/api/” (of 10 lines)
{"url":"http://127.0.0.1:PORT/api/items","method":"GET","resource_type":"fetch","status":500,"duration_ms":20.1,"wait":18.9,[...]}
```
Characters (html, json, har): offset and limit count characters, 12000 by default. query shows up to 20 places with
the text around each; offset=<at> then reads from one.
```call
get_artifact(run_id='RUN_ID', name='inspect-ID.html', query='<form')
```
Text drawn in an image (a banner, a canvas, a chart) is not in the page's markup. ocr=true returns the text read in
an image, one line per text line, instead of the image (local OCR first, then a vision model; you are not asked to look):
```call
get_artifact(run_id='RUN_ID', name='failure-ID.jpg', ocr=True)
```
```text
Text read from failure-ID.jpg by rapidocr-local (2 lines):
Payment failed
Card declined
```
With no OCR available the reply says why and NEXT: names the call without ocr, which returns the image to look at.
A reply ends with NEXT: and the call for the next part when there is more. A name is a plain file name from the
list; nothing outside the run's folder can be read.

## In a scenario
The same look as a step, at any point of a journey (after signing in, after opening a dialog):
```call
test_website(url='http://127.0.0.1:PORT', checks=[], scenarios='name: Cart\nsteps:\n  - goto: /cart\n  - inspect: cart\n')
```
For every request and console message of a normal run, pass settings={'capture_network': 'full', 'capture_console': 'all'}.
