# Failure replies and what to call next

Most failures are plain text, not exceptions: the reply says what was wrong and nothing was changed unless it says so.
After the sentence come two fixed lines: read these first.
```text
CODE: not_found | missing_argument | invalid_argument | invalid_scenario | invalid_settings | needs_user_consent |
      not_allowed | wrong_state | nothing_to_do | not_available
NEXT: the call or action that resolves it
```
needs_user_consent: ask the person; repeat the call with the flag it names only on their yes. One reply has no CODE
line: scenarios passed in a wrong shape to test_website get one line that names get_scenario_format.
The id in the message is the one you sent. NAME and ID stand for real values. The sentences, by cause:

## 1. An id is unknown
- `run ID does not exist` (get_run, wait_run, list_issues, get_run_summary, get_coverage, list_untested, accept_baseline,
  resume_run, export_report, get_user_actions, get_load_stats)
- `project ID does not exist` (get_settings, run_project, set_project_context, find_app_url, update_project_settings)
- `Project not found.` (delete_project), `Scenario not found.` (update_scenario, delete_scenario)
- `Issue not found.`, `Issue not found in run RUN_ID.`, `Give issue_id, as the run report shows it (#...).` (get_issue)
- `request not found`, `permission request not found`, `this sign-in request is no longer waiting`
Next: list_projects() for project ids, the run report for run, issue and request ids. A request id that was already
answered is gone: get_run(run_id='RUN_ID') shows what the run waits for now.

## 2. The run is not in the right state
- `run ID is not running` (pause_run: it already ended or belongs to another process)
- `Nothing to resume: the run is neither paused nor interrupted with scenarios left.` (resume_run)
- `run ID is not waiting for setup answers` (answer_run_setup), `run ID is not a load test that is running now` (adjust_load)
- `this request is no longer waiting for an answer (it is answered)`, `the answer is empty; give one, or decline` (answer_request)
- `Nothing changed: run ID is still running; reclassify after it finished` (set_failure_cause)
Next: get_run(run_id='RUN_ID') and read STATE (get_guide(topic='flow')).

## 3. Bad input; nothing was started
- `Give the URL where the app is running, including http:// (for example http://localhost:3000).` (test_website)
- `Give project_path (the source folder), url (where the app runs), or both.`, `The url needs http:// or https://` (connect)
- `The scenarios are not valid: step 1: unknown action 'gotoo' (did you mean goto?). See get_scenario_format [...]`
  Next: validate_scenarios(scenarios='...'), fix, resend. add_scenario says `Not saved: invalid YAML at line 1 [...]`.
- `unknown checks: “bogus”. Nothing was started. Each check: a11y: ...` Next: use a name from get_guide(topic='checks').
- `signin must be "skip" (do not sign in) or "ask" [...]. Nothing was started.`
- `No scenarios arrived, and the goal asks to run only scenarios, so nothing was started [...]` Next: pass scenarios=...
- `skip_checks (and the forms rule) left out every check [...] so nothing was started.` Next: skip fewer checks.
- `there is nothing to run: no enabled scenarios` Next: add_scenario, or test_website with a goal.
- `the project has no URL yet; set its base URL first [...]` Next: set_project_context(project_id='PROJECT_ID', base_url='http://...').
- `Not started: ...` (start_load_test) with the reason; `load test settings: ...; see get_load_test_format`.

## 4. A value is outside the allowed ones
The call is refused before it runs, as an error whose text starts `Error executing tool NAME:` and names the argument
with `Input should be ...` and the allowed values (cause, format, kind, severity, origin, signin). Next: repeat the call
with one of the listed values. `unknown setting 'x'. Project settings: ...` (update_project_settings) lists the valid keys;
`Nothing changed: no failed scenario named “X”; failed: A, B` (set_failure_cause): copy the name from the report.

## 5. The person must agree first; nothing was changed
- `start_command was not saved: ... is not an ordinary dev-server command [...]. Ask the user; if they agree, call again with user_confirmed=true.`
- `Not changed: allow_destructive lets LeanQA do more to the app [...]. Ask the user; if they agree, call again with user_confirmed=true.`
- `Not started: HOST is not on this machine or a private network [...]` and `Not started: POST /path change data on every request [...]`
  (start_load_test): ask, then user_confirmed=true, or add the host to load.allow_hosts.
- `Not changed: ... would let LeanQA run shell commands on this machine [...]` (update_project_settings)
Next: ask the person in plain words, repeat the call with user_confirmed=true only on their yes.

## 6. An answer did not reach the run
- `Nothing recorded: answer_permission needs permission_id (the id after PERMISSION #) and allow: [...]`
- `#ID is a SIGNIN request: answer with JSON like {"identifier": "...", "password": "..."}, or decline=true [...]`
- `#ID is still unanswered after 2 reports: your last answer was not recorded [...] Call answer_permission(...)`
  Your earlier call was refused before it ran. Use the exact call the line gives.
- `Give at least one answer.` (answer_requests with an empty list)

## 7. LeanQA has no model for this
- `no text model is configured; add one in Settings or set LEANQA_TEXT_MODEL. Write the journeys yourself instead: get_scenario_format, then add_scenario.` (suggest_scenarios)
- `STATE: needs_agent (request kind: plan)` at the start of a reply: your goal describes a journey and nothing was started. Next:
  write the scenario (the reply has a stub) and send test_website(url='http://...', scenarios='...').
- `folder not found: PATH` (analyze_project, connect with a wrong project_path): give an absolute path.

## 8. Not an error, but the run did not do what you expect (read the report lines)
- `Reason: ... exited before the app came up with exit code 3` with STATE interrupted: fix the start command, then resume_run.
- `Waited 300s, the most one call waits (LEANQA_AGENT_WAIT_MAX_S); the run is still going.` Next: wait_run again.
- `NOT OPENED: PATH was never opened (...)`, `Role NAME: NOT TESTED, sign-in blocked by a captcha` or `its sign-in secrets were not given`: say so; pass secrets or ask the person.
- `WRITES HELD BACK: N button(s) not clicked [...]`: approve_side_effects=true lets them through, only on the person's word.
- `NOTE: N server error(s) may come from load [...]`: run again when the app is idle before you call them defects.
- `HOST: this machine was busy during the run [...]; timings were filed as info only.`
- `UNVERIFIED: N expectation(s) written by a model failed without ever having held`: not app defects.
- `FAILURES: App defects 0 · Harness problems 1 (scenario 1)`: the harness was wrong; see set_failure_cause in get_guide(topic='recipes').
