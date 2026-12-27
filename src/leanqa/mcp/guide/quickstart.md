# Quickstart: from nothing to a list of issues

Calls are written name(arg=value). Values are JSON (true, false, lists, objects). Every reply is plain text
except get_run_summary and list_issues(format='json'). RUN_ID and PORT stand for real values. Replies are
real and trimmed; [...] marks cut lines.

1. connect (once per project; it is remembered). Declare only what you can really do for LeanQA.
```call
connect(url='http://127.0.0.1:PORT', capabilities=['read_code'], context='Demo shop: products, contact form, sign in.')
```
```text
Connected to LeanQA (protocol 1). Project PROJECT_ID: 127.0.0.1:PORT
LeanQA found by itself: 0 page routes in the code [...]; 8 scenarios (0 imported from the project's own tests, 8 generated standard checks)
You declared: read_code
[...]
NEXT: test_website(url='http://127.0.0.1:PORT', goal='everything') or run_project('PROJECT_ID'); for one part: test_website(url, paths=[...], checks=[...]).
```
Add project_path='/absolute/path/of/the/source/folder' when you have it: LeanQA then reads routes and tests.

2. Start the run. wait_seconds is how long this call may hold before it returns a run that is still going.
```call
test_website(url='http://127.0.0.1:PORT', goal='everything', wait_seconds=45)
```
```text
PLAN: the forms check was left out: approve_side_effects is false. Pass approve_side_effects=true to run it, or checks=[..., "forms"] to be asked first.
Run RUN_ID: RUNNING
STATE: running
PROGRESS: 1% (scenario 0/7, starting), 0 issues so far, 1s elapsed
NEXT: wait_run('RUN_ID', wait_seconds=60).
```

3. Wait. This costs no tokens. Repeat while the STATE line says running; use the number NEXT suggests.
```call
wait_run(run_id='RUN_ID', wait_seconds=60)
```
```text
Run RUN_ID: FAILED (audit: 4 blocking issues (critical/high); scenarios passed) in 47s. Scenarios: 7/7 passed. Pages: 7. [...]
New: 14 · fixed: 0 · still open: 0 (no baseline yet; accept_baseline(run_id) stops reporting these again)
COVERAGE: 7 pages. SCOPE INCOMPLETE: 6 check(s) did not run somewhere; get_coverage('RUN_ID') says which and why. Do not report those parts as tested.
STATE: done
New issues (worst first):
[high] a11y: Accessibility: Images must have alternative text (/) #a9e5edea8f05
[high] console: Uncaught JavaScript exception: undefinedFunctionCall is not defined (/products) #c4eaee8da213
[medium] link: Link is broken (404): http://127.0.0.1:PORT/sale (2 pages: /, /sale) #1338241254dc
[...]
NEXT: get_issue(issue_id='#...') for detail and screenshot; list_issues('RUN_ID', new_only=true) for every new one; fix, then run again.
```
STATE done means the run is finished. If STATE is needs_agent, needs_user, paused or interrupted, stop here and
read get_guide(topic='flow') and get_guide(topic='requests').

4. List what to fix. One line per rule; the id after # is what get_issue takes.
```call
list_issues(run_id='RUN_ID', min_severity='medium')
```
```text
[high] a11y: Accessibility: Images must have alternative text (/) #a9e5edea8f05
[...]
(2 below medium not shown; min_severity='info' shows them)
```

5. Read one issue: explanation, elements, screenshot path.
```call
get_issue(issue_id='#c4eaee8da213')
```
```text
[high] console: Uncaught JavaScript exception: undefinedFunctionCall is not defined
URL: http://127.0.0.1:PORT/products
Scenario: Explore every page and audit it
[...]
Screenshot file: /path/to/home/artifacts/RUN_ID/page-2da02e2bb3eb.jpg
```

6. Fix the code, then run the same test again. The report counts what is new, fixed and still open.
```call
test_website(url='http://127.0.0.1:PORT', goal='everything')
```

7. Before you tell the user a part was tested, read the COVERAGE line. get_coverage says what did not run and why.
```call
get_coverage(run_id='RUN_ID', only_gaps=true)
```
```text
/products (opened by click)
    not run: clicks: no clickable control was found
```

Next: get_guide(topic='recipes') for common jobs, get_guide(topic='checks') to test only one part.
