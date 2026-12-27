# JSON documents: get_run_summary and list_issues(format='json')

Both return JSON as a string. Parse it; never parse the text report. A key with nothing to say may be absent in
list_issues; in get_run_summary the keys below are always present (null or empty when not applicable).

## get_run_summary(run_id='RUN_ID')
| Key | Type | Meaning |
|---|---|---|
| run_id | string | The run. |
| status | string | passed, failed, incomplete, interrupted, cancelled, or an active status while it runs. |
| verdicts | object or null | {scenarios, audit, blocking_issues}: each of scenarios and audit is passed or failed; blocking_issues counts critical and high. null before the run finished. |
| scenarios | object | {total, passed, failed, skipped?, incomplete?, incomplete_names?, added?, failures: [...]}. |
| scenarios.failures[] | object | {name, error, cause, step?, element?, host?, reclassified?}. cause: app, scenario, tool, environment, unclear. reclassified: {from, note, at} after set_failure_cause. element: box and styles of the target. |
| app_defects | string[] | Names of failed scenarios caused by the app. |
| scenario_problems | string[] | Failures whose cause is scenario, plus titles of locator issues (the scenario cannot run as written). |
| leanqa_problems | string[] | Failures whose cause is tool (LeanQA missed what the browser shows). |
| environment_problems | string[] | Failures whose cause is environment (gateway, tunnel, network). |
| harness_problems | string[] | scenario, tool and environment failures together. |
| unclear | string[] | Failures with no cause yet. |
| failure_split | object | Counts: {app, harness, scenario, tool, environment, unclear}. |
| findings | object | New findings; see below. |
| changed_pages | string[] | Pages the changed_files lead to (empty without changed_files). |
| blocked_hosts | object[] | Outside hosts the browser did not reach: {host, count, related}. related: true if an error followed. |
| resolved_plan | object | What the run was set to do: {scenarios: [{name, added}], paths, checks, goal_used, pages_opened}. added: LeanQA planned it, you did not give it. |
| untested_routes | number | Routes known from code or links that were not opened; list_untested(run_id) says why. |
| scope | object or null | {paths, checks, selector, follow_links, scenarios, ignored?}: what test_website or run_project was asked to cover. null for a full run. checks ['none'] means scenarios only. |
| coverage | object or null | {state, pages, gaps, text}. state: complete, incomplete or no_checks. Read it before you say a part was tested. |
| notices | object[] | {title, detail, level}: things LeanQA wants you to know (level attention or info). |
| artifacts_dir | string | Folder of this run's screenshots and exports. |
| screenshots | object[] | {name, path, source}: source is step, failure or issue. |

findings: {new_on_changed_pages: item[], new_elsewhere: item[], new_groups: number, new_findings: number,
known: number or null, fixed: number or null, partly_fixed: object[], baseline_from: object or null}.
An item is {id, severity, kind, title, pages, occurrences, after_step?}. known = still open from the baseline or the
previous run; fixed = gone since then. Without changed_files every new finding is in new_elsewhere.
Note: an item's id here is LeanQA's internal id. The text report and list_issues show the stable reference
(#...): use that one in get_issue.
```text
{"run_id": "RUN_ID", "status": "failed", "verdicts": {"scenarios": "failed", "audit": "failed", "blocking_issues": 1}, "scenarios": {"total": 1, "passed": 0, "failed": 1, "failures": [{"name": "Orders", "error": "step 2 (ask_agent {expect: '3', [...]): the agent's answer “5” does not contain “3”", "cause": "app", "host": "127.0.0.1:PORT", "step": 2}]}, "app_defects": ["Orders"], "scenario_problems": [], [...], "failure_split": {"app": 1, "harness": 0, "scenario": 0, "tool": 0, "environment": 0, "unclear": 0}, "findings": {"new_on_changed_pages": [], "new_elsewhere": [{"id": "6e3640fa71a4", "severity": "high", "kind": "assertion", "title": "Scenario “Orders” failed at step 2", "pages": ["/about"], "occurrences": 1, [...]}], "new_groups": 1, "new_findings": 1, "known": 0, "fixed": 0, [...]}, [...]}
```

## list_issues(run_id='RUN_ID', format='json')
Top level: run_id (string), status (string), count (number), by_origin ({own, site, third_party: counts, zero ones left out}),
issues (array, own first, then site, then third_party; worst first inside each), truncated (number, only when whole issues
were cut to keep the text under 200000 characters). severity or min_severity, and origin, apply; kind, new_only, group and limit do not.

| Issue key | Type | Meaning |
|---|---|---|
| id | string | Stable reference "#..." (same problem, same id across runs). Use it in get_issue(issue_id=...). |
| row_id | string | Internal id of this occurrence. get_issue accepts it too. |
| severity | string | critical, high, medium, low, info. |
| kind | string | console, network, a11y, layout, image, link, form, security, seo, perf, i18n, visual, assertion, locator, coverage, load, interaction, overlay, state. |
| rule | string | Grouping key, e.g. "seo:Page has no meta description". |
| title | string | One line. |
| url | string | Page where it was found. |
| selector | string | First affected element (CSS), when there is one. |
| selectors | string[] | All affected elements listed. |
| role | string | First sign-in role it was found as; empty when signed out. |
| roles | string[] | All such roles. |
| origin | string | own (counts for pass/fail), third_party, site. |
| status | string | open, or as accepted into the baseline. |
| scenario | string | Scenario that found it. |
| message | string | The explanation (same as description). |
| step | number | Failed step number, for assertions. |
| after_step | string | Which step the page was captured after. |
| occurrences | number | How often it was seen in this run. |
| screenshot | string | Path below the panel's /artifacts/. |
| screenshot_file | string | Absolute file path of the screenshot. |
| evidence | object | Proof: description, viewport, pages, html, resource, status, metrics, form, payload, link, endpoint, call_log, and similar. |
| counted | boolean | false on third_party and site issues: they never fail the run. |
| not_counted_because | string | Why counted is false. |
```text
{"run_id": "RUN_ID", "status": "passed", "count": 1, "by_origin": {"own": 1}, "issues": [{"id": "#dd3941430579", "row_id": "ROW_ID", "severity": "low", "rule": "seo:Page has no meta description", "kind": "seo", "title": "Page has no meta description", "url": "http://127.0.0.1:PORT/about", "origin": "own", "status": "open", "scenario": "Requested: /about", "message": "Search engines will invent a snippet for this page.", "occurrences": 1, "screenshot": "/artifacts/RUN_ID/page-a82fba1eef23.jpg", [...]}]}
```
