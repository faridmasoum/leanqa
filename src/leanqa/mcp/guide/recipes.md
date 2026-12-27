# Recipes

Each recipe is a call sequence. After every start call, follow STATE (get_guide(topic='flow')). RUN_ID, PROJECT_ID,
PORT, URL stand for real values. Anything that touches forms, starts the app or sends load needs the person's yes first.

## 1. Test one page only
```call
test_website(url='http://127.0.0.1:PORT', paths=['/checkout'])
wait_run(run_id='RUN_ID', wait_seconds=60)
get_coverage(run_id='RUN_ID', only_gaps=true)
```
Only /checkout (and what is under it) is opened. Add checks=['a11y', 'forms'] to pick checks. Real SCOPE line:
`SCOPE: only /about; checks: seo, a11y.`

## 2. Accessibility only
```call
test_website(url='http://127.0.0.1:PORT', checks=['a11y'])
test_website(url='http://127.0.0.1:PORT', checks=['a11y', 'mobile'], paths=['/', '/products'])
```
A goal such as 'accessibility' also adds a keyboard pass and explores the whole site; checks is exact.

## 3. Re-test after a fix
```call
run_project(project_id='PROJECT_ID', changed_files=['resources/views/pages/about.blade.php'], only_changed=true)
```
```text
New: 7 · fixed: 0 · still open: 0 (no baseline yet; accept_baseline(run_id) stops reporting these again)
Changed files: 1 -> 1 pages tested first
New issues on the pages your change touches (1):
[medium] i18n: Unrendered placeholder visible to users: {{ company.founded }} (/about) #4b9017202a7f
New issues elsewhere (6; on other pages too, e.g. the shared layout):
```
changed_files is the output of `git diff --name-only`. A file that maps to no page (a layout) makes it a full run. The
changed pages test forms too, so the run may ask a PERMISSION. With test_website, name the pages: paths=[...]
plus changed_files=[...] and project_path='/abs/path'; only_changed does not narrow test_website without paths.
Read "fixed: N" in the New line to see what the fix removed.

## 4. Test behind a sign-in, with secrets
```call
test_website(url='http://127.0.0.1:PORT', checks=['none'], scenarios='name: Sign in\nsteps:\n  - goto: /login\n  - fill: {target: {label: Username}, value: demo}\n  - fill: {target: {label: Password}, value: "${QA_PASSWORD}"}\n  - click: {role: button, name: Sign in}\n  - expect_url: /dashboard\n', secrets={"QA_PASSWORD": "PASSWORD"})
```
The value is used for this run only, redacted from reports, never stored. For every later run declare roles in
leanqa.yml (get_project_file_format) and pass secrets={"QA_ADMIN_PASSWORD": "..."} to run_project. If the run parks on
SIGNIN, answer_signin(request_id='ID', identifier='demo', password='PASSWORD') or skip=true.

## 5. CI or unattended run
```call
test_website(url='http://127.0.0.1:PORT', unattended=true, checks=['a11y', 'links'], wait_seconds=300)
export_report(run_id='RUN_ID', format='junit')
```
unattended=true never waits for a person; one call returns the finished report; undeclared questions take the safe
answer (forms not submitted, app not started, sign-in skipped). In scripts: `leanqa run --project PROJECT_ID --fail-on high`
exits 1 on new issues at that severity or worse (connect prints the exact command). Declare answers in leanqa.yml to
test forms unattended.

## 6. Triage failures; mark a harness-caused one
```call
get_run_summary(run_id='RUN_ID')
get_issue(issue_id='#ISSUE_REF')
set_failure_cause(run_id='RUN_ID', scenario='Orders', cause='scenario', note='the expected count was a guess')
```
```text
“Orders” step 2: app -> scenario. Run RUN_ID is now incomplete. App defects 0 · Harness problems 1 (scenario 1).
```
In scenarios.failures[] each failure has a cause. Check the step in the browser evidence first. cause: app (the app is
wrong), scenario (your scenario cannot run as written), tool (LeanQA missed what the browser shows), environment (gateway,
tunnel, network). A run whose only failures are the harness's ends incomplete, not failed.

## 7. Accept a known issue into the baseline
```call
accept_baseline(run_id='RUN_ID', issue_ids=['#c4eaee8da213'])
```
```text
Accepted 1 issue(s) into the project's baseline.
```
Later reports count it as still open, not new. Do it only when the person agrees the issue can wait. Without issue_ids
every issue of the run is accepted. clear_baseline(project_id='PROJECT_ID') undoes all of it (ask first).

## 8. See what was not tested
```call
get_coverage(run_id='RUN_ID', only_gaps=true)
list_untested(run_id='RUN_ID')
```
```text
/products (opened by click)
    not run: clicks: no clickable control was found
/reports/:id: needs_params
To cover needs_params: give example values (routes.params / routes.values / routes.params_file).
```
Reasons: needs_signin, needs_params, not_reached, page_limit, excluded, error. Tell the person which parts were not tested.

## 9. Run a saved project's scenarios
```call
list_scenarios(project_id='PROJECT_ID')
run_project(project_id='PROJECT_ID', scenario_ids=['SCENARIO_ID'], secrets={"QA_PASSWORD": "PASSWORD"})
```
Without scenario_ids every enabled scenario runs, the generated standard checks included. Save yours with
add_scenario(project_id='PROJECT_ID', scenario_yaml='...') or save_scenarios=true on test_website.

## 10. Smoke load test on a local server
```call
start_load_test(project_id='PROJECT_ID', kind='smoke', paths=['/', '/products'])
wait_run(run_id='RUN_ID', wait_seconds=60)
```
The host must be this machine or a private network; otherwise ask the person (get_guide(topic='load')).

## 11. Export a report
```call
export_report(run_id='RUN_ID', format='html')
```
```text
Saved: /path/to/home/artifacts/RUN_ID/report.html
Also at http://127.0.0.1:7878/api/runs/RUN_ID/report.html
```
Formats: json, xml (also junit, junit.xml: for CI), html.
