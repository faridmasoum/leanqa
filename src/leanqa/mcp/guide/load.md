# Load and stress tests

Simulated visitors send HTTP requests to the app at the same time. No browser is involved (browser_probe=true adds one
real page load every 10 s). It is a run like any other: wait_run, pause_run, resume_run and cancel_run work on it.
Full reference, defaults and the load: block of leanqa.yml: get_load_test_format.

## Kinds (default visitors, default seconds)
- smoke (2, 30): a handful of visitors: does the app answer correctly under parallel use at all.
- load (20, 120): ramp up, hold, ramp down: is it fast enough at normal peak.
- stress (100, 300): raise visitors step by step until a threshold breaks: the breaking point.
- spike (100, 180): a sudden jump and back: does it survive, and how fast does it recover.
- soak (20, 1800): steady visitors for a long time: does it slow down or start failing.
- burst (20 clients, 3 rounds): the same request at the same instant: races and double submissions (they show on a write target).

## Consent rule
- Load goes only to this machine and private networks (localhost, 10.x, 192.168.x, *.local, *.test).
- Any other host needs the person's agreement: add it to load.allow_hosts in leanqa.yml, or pass user_confirmed=true. Ask first.
- Writes (POST, PUT, PATCH, DELETE targets) also need user_confirmed=true. Run them against a throwaway database.
- LeanQA's own limits (LEANQA_LOAD_MAX_USERS 200, LEANQA_LOAD_MAX_DURATION_S 1800) cannot be raised by you.
```text
Not started: staging.example.com is not on this machine or a private network. A load test sends many requests, which can slow down or bring down a real site and may count as an attack. Ask the user first; then add the host to load.allow_hosts in leanqa.yml, or pass user_confirmed=true.
Not started: POST /contact change data on every request. Ask the user first, then pass user_confirmed=true (or approve_side_effects=true), against a throwaway database.
```

## Start
The project must exist (connect). paths=['/', '/products'] are GET targets; targets=[{path, method, body, headers, weight}]
gives control. thresholds={p95_ms, error_rate, abort_error_rate}. stages=[{users, duration_s}] replaces the kind's plan.
rps caps requests per second; think_ms is the pause between a visitor's requests; role signs in as a leanqa.yml role first.
```call
start_load_test(project_id='PROJECT_ID', kind='smoke', paths=['/', '/products'], wait_seconds=3)
```
```text
Run RUN_ID: RUNNING
STATE: running
PROGRESS: 11% (scenario 1/1 “Load test”, step 1/1), 0 issues so far, about 37s left, 3s elapsed
LOAD: smoke, stage 1/2, 2 visitors, 1.7 req/s, p95 33.4ms, 0.0% failed, 0 rate-limited (last 10s); 2s of 30s
NEXT: wait_run('RUN_ID', wait_seconds=46).
```

## Watch
```call
get_load_stats(run_id='RUN_ID')
```
```text
Run RUN_ID: RUNNING
LOAD: smoke, stage 1/2, 2 visitors, 1.7 req/s, p95 33.4ms, 0.0% failed, 0 rate-limited (last 10s); 2s of 30s
So far: 5 requests, p50 19.5ms, p95 33.4ms, p99 33.4ms, answers {'200': 5}
NEXT: adjust_load('RUN_ID', users=..|rps=..|extend_s=..|next_stage=true), pause_run / resume_run / cancel_run('RUN_ID'), or wait_run('RUN_ID').
```
wait_run holds without tokens and shows the same LOAD line.

## Adjust (only while it runs)
- adjust_load(run_id='RUN_ID', users=3): hold exactly 3 visitors; users=-1 goes back to the plan.
- adjust_load(run_id='RUN_ID', rps=100): cap requests per second for all visitors; rps=0 removes the cap.
- adjust_load(run_id='RUN_ID', extend_s=60): make the current stage 60 s longer.
- adjust_load(run_id='RUN_ID', next_stage=true): end the current stage now.
```text
Load test RUN_ID: users 3.
LOAD: smoke, stage 1/2, 2 visitors (held at 3 by adjust_load), 1.7 req/s, p95 33.4ms, 0.0% failed, 0 rate-limited (last 10s); 2s of 30s
```
On a run that is not a running load test: "run RUN_ID is not a load test that is running now".

## Read the result
```call
wait_run(run_id='RUN_ID', wait_seconds=90)
```
```text
Run RUN_ID: PASSED in 35s. Scenarios: 1/1 passed. Pages: 0. [...]
LOAD smoke: 191 requests, peak 3 visitors, 5.5 req/s average, p50 8.5ms / p95 82.4ms / p99 204.5ms, 0.0% failed.
Per stage and over time: get_load_stats('RUN_ID').
STATE: done
No issues found.
[...]
```
get_load_stats(run_id='RUN_ID') after the end adds one line per stage. The report also gives, when they apply: the
breaking point (stress), where rate limiting starts and who sent the 429, recovery after a spike, slowdown over time
(soak), and races (burst). Each finding is an issue of kind load; high ones fail the run (list_issues(run_id='RUN_ID', kind='load')).
A failed request is no answer, a timeout, a 5xx, or a 4xx other than 429. 429 is counted apart.
