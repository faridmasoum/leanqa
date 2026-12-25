# Run states and the one call to make next

Every report has a STATE line. Read it first. Report text around it changes with the run; do not rely on
line positions. A finished run says STATE: done.

| STATE | Meaning | The one call to make |
|---|---|---|
| running | queued, starting or running | wait_run(run_id='RUN_ID', wait_seconds=N), N as NEXT says |
| needs_agent | parked for you: REQUEST #id lines | answer_request(request_id='ID', answer='...') or decline=true |
| needs_user | parked for the person: PERMISSION, SIGNIN or SETUP lines | ask the person, then answer_permission, answer_signin or answer_run_setup |
| paused | a person (or you) paused it | nothing, unless the person says resume_run or cancel_run |
| interrupted | stopped from inside: server restart, app or browser did not start, crash | resume_run(run_id='RUN_ID') |
| done | finished: passed, failed, incomplete or cancelled | list_issues(run_id='RUN_ID') and fix, or stop |

Details of each reply are in get_guide(topic='requests') (needs_agent, needs_user) and get_guide(topic='errors').

## The three lines
STATE and NEXT are in every report; PROGRESS only while the run is going.
- STATE: one word from the table.
- PROGRESS: percent, then where the run is, issues so far, time left or elapsed. "N testing, M waiting" means time
  spent waiting for an answer is not counted as testing.
- NEXT: the exact call LeanQA suggests. wait_seconds in it fits the time left (at most LEANQA_AGENT_WAIT_MAX_S,
  default 300). A longer wait_seconds is cut and the reply says so; call wait_run again.

The first line of a report is the outcome: RUNNING, WAITING_AGENT, WAITING_PERMISSION, WAITING_SIGNIN, PAUSED,
INTERRUPTED, PASSED, FAILED, INCOMPLETE or CANCELLED. INCOMPLETE: no app defect found, but some scenarios could
not be judged (a harness problem, see set_failure_cause in get_guide(topic='recipes')).

## Real excerpts
running:
```text
Run RUN_ID: RUNNING
STATE: running
PROGRESS: 1% (scenario 0/7, starting), 0 issues so far, 1s elapsed
NEXT: wait_run('RUN_ID', wait_seconds=60).
```
needs_agent:
```text
Run RUN_ID: WAITING_AGENT
STATE: needs_agent
PROGRESS: 52% (scenario 1/1 “Orders”, step 2/2), 0 issues so far, about 2s left, 7s testing, 0s waiting (waiting for the coding agent)
REQUEST #REQ_ID [db_query] answer with answer_request('REQ_ID', answer=...) as the result as plain text: one value, or a few short lines; answer_request('REQ_ID', decline=true) if you cannot:
How many products are in the database?
NEXT: answer the requests above, then wait_run('RUN_ID', wait_seconds=15).
```
needs_user:
```text
Run RUN_ID: WAITING_PERMISSION
STATE: needs_user
PERMISSION #PERM_ID needs the user's consent (answer_permission(permission_id='PERM_ID', allow=true|false)): Submit test data (empty, invalid and unusual values) into forms on http://127.0.0.1:PORT
NEXT: ask the user, relay the answer, then wait_run('RUN_ID', wait_seconds=15).
```
paused (reported once with PAUSED BY; later waits hold quietly):
```text
Run RUN_ID: PAUSED
STATE: paused
PAUSED BY: you (the coding agent) (the coding agent paused it), at 5%, scenario 1/7 “Explore every page and audit it”, step 1/1.
NEXT: do nothing unless the user tells you to. They resume it from the test bar or the panel; on their word use resume_run('RUN_ID') or cancel_run('RUN_ID'). [...]
```
interrupted:
```text
Run RUN_ID: INTERRUPTED in 0s. Scenarios: 0/0 passed. Pages: 0. [...]
Reason: `python -c "..."` exited before the app came up with exit code 3: no database
INTERRUPTED: 0 of 8 scenarios finished and are kept below. Left (8): “Explore every page and audit it”, [...]. resume_run('RUN_ID') runs only those, in this run.
STATE: interrupted
NEXT: resume_run('RUN_ID') runs the scenarios that are left, in this run.
```
Fix the cause named in Reason: first (start command, database, browser). Pass the same secrets to resume_run again.

done (a finished run lists its new issues, or says there are none):
```text
Run RUN_ID: PASSED in 4s. Scenarios: 1/1 passed. Pages: 1. [...]
STATE: done
No issues found.
NEXT: nothing to fix. get_coverage('RUN_ID') shows what was tested and what was not; run again after the next change.
```

## USER ACTIONS
A report can list USER ACTIONS: what a person did (paused, resumed, cancelled, closed the window, answered or
refused a request, changed settings). Tell the user each NEW one. Never undo it and never restart the run on your
own. get_user_actions(run_id='RUN_ID') lists them all. wait_run returns as soon as a person acts.

## When you have a shell
`leanqa wait RUN_ID` blocks without tokens and exits: 0 passed, 1 problems, 2 needs input or paused, 3 timeout,
4 server unreachable or run unknown, 5 interrupted, 6 incomplete.

## Status words in the code
queued, starting, running (STATE running); waiting_agent (needs_agent); waiting_permission, waiting_signin
(needs_user); paused; interrupted and error (STATE interrupted); passed, failed, incomplete, cancelled (done).
