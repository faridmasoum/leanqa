# Requests: REQUEST, PERMISSION, SIGNIN, SETUP

A run parks itself when it needs an answer. The STATE line says who must answer.

| In the report | STATE | Who answers | Tool |
|---|---|---|---|
| REQUEST #id [kind] | needs_agent | you, from what you can read or run | answer_request, answer_requests |
| PERMISSION #id | needs_user | the person | answer_permission |
| SIGNIN #id | needs_user | you, with an account you know exists; else the person | answer_signin or answer_request |
| SETUP #id | needs_user | the person | answer_run_setup |

Never invent data. A declined request is better than a wrong answer: the run goes on with what LeanQA does alone.
After any answer, call wait_run as the reply's NEXT line says.

## REQUEST (needs_agent)
```text
REQUEST #REQ_ID [test_account] answer with answer_request('REQ_ID', answer=...) as JSON {"identifier": "...", "password": "..."}; answer_request('REQ_ID', decline=true) if you cannot:
The app at http://127.0.0.1:PORT/login asks to sign in with: username, email or phone number, password. Give a test account that exists in the development database (from the seeders, or one you create).
```
Kinds, and the answer each takes (LeanQA only sends a kind whose capability you declared in connect):
- question: short text. plan: scenarios in YAML (get_guide(topic='scenarios')). project_info: JSON {"base_url": "...", "start_command": "..."}.
- test_account: JSON {"identifier": "...", "password": "..."}. db_query: the result as text, one value or a few lines.
- seed: text saying what was created. command: the last lines of the output. look: answer in the format the request names.
```call
answer_request(request_id='REQ_ID', answer='{"identifier": "demo", "password": "PASSWORD"}')
answer_request(request_id='REQ_ID', decline=true)
answer_requests(answers=[{"request_id": "A", "answer": "3"}, {"request_id": "B", "decline": true}])
```
```text
#REQ_ID recorded. Run RUN_ID continues. NEXT: wait_run('RUN_ID', wait_seconds=60).
```
You may answer yourself: what you read in code or query in the development database (a seeded account, a count),
a command's output. Ask the person first for: anything that changes data (seed and command requests also raise a
PERMISSION first), accounts you would have to invent, anything on a real site.

## PERMISSION (needs_user)
```text
PERMISSION #PERM_ID needs the user's consent (answer_permission(permission_id='PERM_ID', allow=true|false)): Submit test data (empty, invalid and unusual values) into forms on http://127.0.0.1:PORT
```
Ask the person, then relay their decision. remember=true keeps the decision for the project.
```call
answer_permission(permission_id='PERM_ID', allow=true)
answer_permission(permission_id='PERM_ID', allow=false, remember=false)
```
```text
Recorded. NEXT: wait_run('RUN_ID', wait_seconds=60).
```
request_id is accepted in place of permission_id. Without both permission_id and allow nothing is recorded.

## SIGNIN (needs_user)
```text
SIGNIN #SIGN_ID http://127.0.0.1:PORT/login asks for: Username, email or phone number, Password (Sign in). Answer with answer_signin (or answer_request with JSON {identifier, password, code}) if you know a working account; else ask the user. skip=true continues without signing in.
```
Send every detail in one call. identifier is a username, email or phone; code is a verification code; extra is another
code the screen names. An account that lets LeanQA in is kept for the project, so the next run does not ask.
```call
answer_signin(request_id='SIGN_ID', identifier='demo', password='PASSWORD')
answer_signin(request_id='SIGN_ID', skip=true)
answer_request(request_id='SIGN_ID', answer='{"identifier": "demo", "password": "PASSWORD", "code": "123456"}')
```
The JSON for answer_request accepts identifier (or email, username), password, code (or otp) and extra. With
read_code declared, the same screen may arrive as a REQUEST [test_account]; answer_signin takes that id too.
Better than answering each time: pass secrets to the run (below) or declare roles in leanqa.yml (get_project_file_format).

## SETUP (needs_user)
Appears when a project file or run settings leave decisions open. One question for the whole run, before the browser starts.
```text
SETUP #SETUP_ID: Before testing, decide once whether LeanQA may: submit test data (empty, invalid and hostile values) into forms (submit_forms: true|false); when a page asks to sign in and no account is declared: skip it, or ask (signin: skip|ask). Ask the user once, then answer_run_setup('RUN_ID', start_app=true|false, submit_forms=true|false, signin='skip'|'ask'). [...]
```
```call
answer_run_setup(run_id='RUN_ID', start_app=false, submit_forms=true, signin='skip')
```
A question you leave out gets the safe answer (no, skip).

## Flags that settle questions in advance
- approve_side_effects=true (test_website, run_project): the person agreed that LeanQA may submit test data into forms
  and start the app. It allows what leanqa.yml leaves open; a "no" in the file wins. Without it, forms are not planned
  unless you name them (checks=[..., 'forms'] or 'forms' in the goal), and then the run asks. Set it only on the person's word.
- unattended=true: the run never waits for a person. Anything not declared takes the safe answer: forms not submitted,
  app not started, sign-in skipped. One call returns the finished report. Use it for CI.
- user_confirmed=true: the person agreed to something risky. Used by set_project_context (a start_command outside the
  ordinary dev-server forms), update_project_settings (allow_destructive, shell commands) and start_load_test (a host that
  is not this machine, or writes). Ask first; never set it on your own.
- secrets={'NAME': 'value'} on test_website, run_project, resume_run, start_load_test: passwords and codes for this run only.
  Scenarios write ${NAME}. Held in memory, redacted from reports, never stored. Pass them again on resume_run.
- set_project_context(account_identifier=..., account_password=...) stores that password in the project settings, in plain
  form, for every later run. Prefer secrets, and tell the person before storing one.
