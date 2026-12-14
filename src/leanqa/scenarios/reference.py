"""The scenario format, described once. Shown to models, to coding agents (MCP) and in the docs."""

DSL_REFERENCE = """\
A scenario is YAML: {name, steps: [...], viewport?: desktop|tablet|mobile, tags?: [...], role?: ROLE}.
role names an account declared in the project file (signin.roles, see get_project_file_format): the scenario runs
signed in as that role. Without a role it runs signed out (and crawls run once more for every declared role).
Each step is a single-key mapping. TARGET is {role, name} | {label} | {placeholder} | {text} | {testid} |
{css} | {xpath} (prefer role/label/text; they survive redesigns). Paths are relative to the project URL.

Navigation   - goto: /path          - back / forward / reload        - viewport: mobile
Actions      - click: TARGET        - dblclick: TARGET   - hover: TARGET   - check: TARGET   - uncheck: TARGET
             - fill: {target: TARGET, value: "text"}     - select: {target: TARGET, value: "Option"}
             - upload: {target: TARGET, value: path/to/file}                - press: Enter
             - wait: 500 (ms)       - wait_for: TARGET   - screenshot: name
Assertions   - expect_text: "words"          - expect_no_text: "words"      - expect_url: /part (or re:REGEX)
             - expect_title: "words"         - expect_visible: TARGET       - expect_hidden: TARGET
             - expect_value: {target: TARGET, value: "x"}                   - expect_count: {target: TARGET, value: 3}
Smart steps  - crawl: {max_pages: 25, depth: 3}   visit every reachable page and audit each one
             - crawl: {interact: true}           ...and click its buttons, tabs, menus and dialogs one by one
               A crawl starts at the page the scenario is on (with its query) and keeps the session. max_pages: 1
               clicks only that page's controls; stay_under: "/admin/settings" (a path or query prefix such as
               "/wp-admin/admin.php?page=my-plugin", or "here") keeps links and clicks inside one area.
(no AI)      - audit: [a11y, perf, layout, images, links, seo, security, i18n, visual]   audit the current page
             - fuzz_forms           empty / invalid / hostile / double submissions on every form
             - keyboard_nav         tab through the page like a keyboard-only user
             - not_found            how the site answers an unknown address
             - slow_network         first render on a slow connection
             - nav_resilience       back, forward and reload
Vision       - ask_vision: "yes/no question about how the page looks"   (needs a vision model; else skipped)
Agent        - ask_agent: {kind: db_query, question: "How many orders does user demo have?", expect: "3"}
               a check LeanQA cannot do itself, answered by the coding agent behind the run (kinds: question,
               db_query, command; expect is optional, re:REGEX allowed). Skipped when no agent answers.

Every page a scenario visits is audited automatically (console errors, failed requests, accessibility,
layout, images, links, SEO, security headers, text/encoding), so scenarios only need to describe the flow.
A step fails, even when its own check passed, if the app's own code throws an uncaught exception meanwhile, or if
a page it opens is left with an empty main area. (Crawls and other smart steps report such errors as issues.)

Secrets: never write a password into a scenario: it is stored with it. Write ${NAME}, e.g.
  - fill: {target: {label: Password}, value: "${QA_ADMIN_PASSWORD}"}
and pass the value as run_project(secrets={"QA_ADMIN_PASSWORD": "..."}), in the file leanqa.yml signin.env_file
names, or in LeanQA's environment. It is filled in when typed and redacted from every report.

Example:
name: Sign in
steps:
  - goto: /login
  - fill: {target: {label: Email}, value: user@example.com}
  - fill: {target: {label: Password}, value: "${QA_USER_PASSWORD}"}
  - click: {role: button, name: Sign in}
  - expect_url: /dashboard
  - expect_text: Welcome
"""
