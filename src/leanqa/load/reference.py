"""The load-test format, as get_load_test_format gives it to an agent."""

from __future__ import annotations

from .model import DEFAULT_DURATION, DEFAULT_USERS, KIND_HELP

_KINDS = "\n".join(
    f"  {kind:7} {KIND_HELP[kind]} (default {DEFAULT_USERS[kind]} visitors"
    + (f", {DEFAULT_DURATION[kind]}s)" if DEFAULT_DURATION[kind] else ", 3 rounds)")
    for kind in KIND_HELP
)

LOAD_REFERENCE = f"""\
LeanQA load tests: simulated visitors send HTTP requests to the app at the same time. Each visitor has its own
cookies, picks a target, waits for the answer, pauses think_ms (±50%) and goes again. No browser is involved,
except browser_probe=true: one real page load every 10s, to see what a person feels while the app is under load.

start_load_test(project_id, kind, users, duration_s, paths | targets, stages, thresholds, think_ms, rps, role,
                rounds, browser_probe, profile, user_confirmed, wait_seconds, secrets)

kind:
{_KINDS}
  A stage ramps the number of visitors from the previous stage's count to its own over its duration_s; the same
  count again holds it. stages=[{{users: 10, duration_s: 30}}, {{users: 10, duration_s: 120}}, {{users: 0,
  duration_s: 10}}] replaces the kind's plan.

targets: [{{path: "/shop", method: GET, weight: 3}}, {{path: "/api/cart", method: POST, body: {{sku: 1}},
          headers: {{Accept: application/json}}}}]. paths=["/", "/shop"] is short for GET targets. Default: the
          app's public pages (its route list, without sign-in or parameters). Addresses that change state without a
          body (sign out, delete, a nonce in the address) are refused.
thresholds: {{p95_ms: 800, error_rate: 0.01, abort_error_rate: 0.5}}. A failed request is one with no answer, a
          timeout (timeout_s, default 10), a 5xx, or a 4xx other than 429. HTTP 429 is counted apart, with who sent
          it (the app, or a proxy such as Cloudflare). The test stops at once when abort_error_rate of the requests
          of the last 10s failed. stress stops at the first step that breaks p95_ms or error_rate.
rps:      a cap on requests per second for all visitors together. think_ms: 500 by default (0: as fast as possible).
role:     sign in as this role of leanqa.yml signin.roles first; every visitor sends that session's cookies.
burst:    the first target is sent by `users` clients at the same instant, `rounds` times. For a write, the
          report says how many identical writes were accepted: check the data for doubles and lost updates.

Control while it runs (it is a run like any other):
  wait_run(run_id)            waits without tokens; the report has a LOAD line (visitors, req/s, p95, failures).
  get_load_stats(run_id)      live numbers, totals, per stage at the end, the browser probe's page loads.
  adjust_load(run_id, users=50)      hold 50 visitors (users=-1: back to the plan)
  adjust_load(run_id, rps=100)       cap requests per second (rps=0: no cap)
  adjust_load(run_id, extend_s=60)   make the current stage a minute longer
  adjust_load(run_id, next_stage=true)  end the current stage now
  pause_run / resume_run      no visitors while paused; the plan's clock stands still
  cancel_run                  stops it; what was measured is reported

Safety: load goes only to this machine and private networks (localhost, 10.x, 192.168.x, *.local, *.test) unless
the host is in leanqa.yml load.allow_hosts or the user agreed (user_confirmed=true). Writes (POST, PUT, PATCH,
DELETE) need user_confirmed=true too: run them against a throwaway database. LeanQA's own limits
(LEANQA_LOAD_MAX_USERS, default 200; LEANQA_LOAD_MAX_DURATION_S, default 1800) cannot be raised by a project or an
agent.

leanqa.yml:
load:
  allow_hosts: ["staging.example.com"]   # hosts outside this machine that may receive load
  profiles:                              # start_load_test(project_id, profile="peak")
    peak: {{kind: load, users: 50, duration_s: 300, paths: ["/", "/shop"], thresholds: {{p95_ms: 800}}}}
    limits: {{kind: stress, users: 300, thresholds: {{p95_ms: 1500, error_rate: 0.02}}}}

What the report says: requests, visitors, requests/s, p50/p95/p99, failures and their causes, per stage; the
breaking point (stress: the visitor count where a threshold broke, and the last one that held); where rate
limiting starts and who sent it; recovery time after a spike; slowdown from the start to the end of a soak;
burst races. Each finding is an issue of kind `load`; high ones fail the run.

CLI: leanqa load --project ID --kind stress --users 200 --p95 800 --errors 0.01 (exit 1 when a threshold broke).
"""
