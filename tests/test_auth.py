"""Signing in without written steps: recognise the screen, use known details, ask for missing ones."""

from __future__ import annotations

import asyncio
import json
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs

import httpx
import pytest

from leanqa.ai.router import AiRouter
from leanqa.core import LeanQA
from leanqa.engine.auth import classify
from leanqa.scenarios.model import Scenario

USER, PASSWORD, CODE = "demo@example.com", "s3cret-pw", "4321"
PWA_CODE = "135790"
PROTECTED = ["/app/a", "/app/b", "/app/c"]
LINKS = "".join(f'<a href="{p}">{p}</a> ' for p in PROTECTED)

LOGIN = """<html><head><title>Log in</title></head><body><main><h1>Log in</h1>{error}
<form method="post" action="/login">
<label for="email">Email</label><input id="email" name="email" type="email">
<label for="pw">Password</label><input id="pw" name="password" type="password">
<label><input type="checkbox" name="remember"> Remember me</label>
<button type="submit">Log in</button></form>
<a href="/forgot">Forgot password?</a></main></body></html>"""

# A single-page app: phone number first, then a one-time code, no <form> element anywhere.
SPA_LOGIN = """<html><head><title>Welcome</title></head><body><main><h1>Sign in</h1><div id="step"></div>
<script>
const step = document.getElementById('step');
function phone() {
  step.innerHTML = '<label for="m">Mobile number</label><input id="m" type="tel" inputmode="numeric">' +
                   '<button id="go">Continue</button>';
  document.getElementById('go').onclick = () => fetch('/api/send-code', {method: 'POST',
    body: document.getElementById('m').value}).then(code);
}
function code() {
  step.innerHTML = '<p>Enter the verification code</p>' +
    [0, 1, 2, 3].map((i) => '<input class="d" maxlength="1" inputmode="numeric" aria-label="digit ' + i + '">').join('') +
    '<button id="ok">Verify</button>';
  const boxes = Array.from(document.querySelectorAll('.d'));
  boxes.forEach((b, i) => b.addEventListener('input', () => { if (b.value && boxes[i + 1]) boxes[i + 1].focus(); }));
  document.getElementById('ok').onclick = () => fetch('/api/verify', {method: 'POST',
    body: boxes.map((b) => b.value).join('')}).then((r) => r.json()).then((d) => {
      if (d.ok) { localStorage.setItem('token', 't'); location.href = '/spa/a'; }
      else { step.insertAdjacentHTML('afterbegin', '<div role="alert">Wrong code</div>'); }
    });
}
phone();
</script></main></body></html>"""
# Like a real PWA: phone first, then a code typed into a transparent input over six boxes, verified as soon as the
# sixth digit is typed. There is no submit button on that step, only "resend", which must never be pressed.
PWA_LOGIN = """<html><head><title>App</title></head><body><main><div id="root"></div><script>
const root = document.getElementById('root');
function phone() {
  root.innerHTML = '<form id="f"><label for="phone-input">Mobile number</label>' +
    '<select><option>IR</option></select><input id="phone-input" type="tel" inputmode="numeric">' +
    '<button type="submit">Get code</button></form>';
  document.getElementById('f').onsubmit = (e) => { e.preventDefault();
    fetch('/api/send-code', {method: 'POST', body: document.getElementById('phone-input').value}).then(() => {
      history.pushState({}, '', '/pwa/verify'); verify(); }); };
}
function verify() {
  root.innerHTML = '<h1>Verify your mobile number</h1><div style="position:relative;width:300px;height:56px">' +
    '<input id="code-input" type="tel" inputmode="numeric" autocomplete="one-time-code" maxlength="6" ' +
    'style="position:absolute;inset:0;width:100%;height:100%;opacity:0"></div>' +
    '<button type="button" id="resend">Resend code</button>';
  document.getElementById('resend').onclick = () => fetch('/api/resend', {method: 'POST'});
  document.getElementById('code-input').addEventListener('input', (e) => {
    if (e.target.value.length === 6) fetch('/api/verify', {method: 'POST', body: e.target.value})
      .then((r) => r.json()).then((d) => { if (d.ok) { localStorage.setItem('token', 't'); location.href = '/pwa/home'; } });
  });
}
phone();
</script></main></body></html>"""
PWA_GUARD = "<script>if (!localStorage.getItem('token')) location.replace('/pwa/login');</script>"
SPA_GUARD = "<script>if (!localStorage.getItem('token')) location.replace('/spa/login');</script>"


def site() -> Iterator[tuple[str, dict]]:
    hits: dict = {"login": 0, "sent": [], "verify": []}

    class Handler(BaseHTTPRequestHandler):
        def _send(self, status: int, body: str, content_type: str = "text/html", headers: dict | None = None) -> None:
            data = body.encode()
            self.send_response(status)
            self.send_header("Content-Type", content_type + "; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            for key, value in (headers or {}).items():
                self.send_header(key, value)
            self.end_headers()
            self.wfile.write(data)

        def _signed_in(self) -> bool:
            return "session=ok" in self.headers.get("Cookie", "")

        def do_GET(self) -> None:  # noqa: N802
            path = self.path.split("?")[0].rstrip("/") or "/"
            if path == "/":
                self._send(200, f"<html><head><title>Home</title></head><body><main><h1>Home</h1>{LINKS}"
                                "<a href='/login'>Log in</a><a href='/spa/a'>App</a>"
                                "<form><input type=email name=email placeholder='Your email'>"
                                "<button>Subscribe</button></form></main></body></html>")
            elif path == "/login":
                self._send(200, LOGIN.format(error=""))
            elif path in PROTECTED:
                if not self._signed_in():
                    self._send(302, "", headers={"Location": "/login"})
                    return
                self._send(200, f"<html><head><title>Page {path}</title></head><body><main><h1>Page {path}</h1>"
                                f"{LINKS}</main></body></html>")
            elif path == "/pwa/login":
                self._send(200, PWA_LOGIN)
            elif path == "/pwa2/login":
                self._send(200, PWA_LOGIN.replace("/pwa/home", "/pwa2/prep").replace("/pwa/verify", "/pwa2/verify"))
            elif path == "/pwa2/prep":
                # The page after signing in has a short numeric code field of its own (a discount code). It is not
                # another sign-in step and must not make LeanQA ask for a code again.
                guard = PWA_GUARD.replace("/pwa/login", "/pwa2/login")
                self._send(200, f"<html><head><title>Preparation</title>{guard}</head><body><main><h1>Preparation</h1>"
                                "<label for='c'>Discount code</label><input id='c' inputmode='numeric' maxlength='6'>"
                                "<button>Save</button><a href='/pwa2/prep?tab=2'>next</a></main></body></html>")
            elif path in ("/pwa/home", "/pwa/profile"):
                self._send(200, f"<html><head><title>PWA {path}</title>{PWA_GUARD}</head><body><main>"
                                f"<h1>PWA {path}</h1><a href='/pwa/profile'>profile</a></main></body></html>")
            elif path == "/spa/login":
                self._send(200, SPA_LOGIN)
            elif path in ("/spa/a", "/spa/b"):
                self._send(200, f"<html><head><title>SPA {path}</title>{SPA_GUARD}</head><body><main>"
                                f"<h1>SPA {path}</h1><a href='/spa/b'>b</a></main></body></html>")
            else:
                self._send(404, "<h1>Not found</h1>")

        def do_POST(self) -> None:  # noqa: N802
            body = self.rfile.read(int(self.headers.get("Content-Length") or 0)).decode()
            if self.path == "/login":
                hits["login"] += 1
                form = {k: v[0] for k, v in parse_qs(body).items()}
                if form.get("email") == USER and form.get("password") == PASSWORD:
                    self._send(303, "", headers={"Location": "/app/a", "Set-Cookie": "session=ok; Path=/"})
                else:
                    self._send(200, LOGIN.format(error='<div role="alert">Wrong email or password</div>'))
            elif self.path == "/api/send-code":
                hits["sent"].append(body)
                self._send(200, "{}", "application/json")
            elif self.path == "/api/verify":
                hits["verify"].append(body)
                self._send(200, json.dumps({"ok": body in (CODE, PWA_CODE)}), "application/json")
            elif self.path == "/api/resend":
                hits["resend"] = hits.get("resend", 0) + 1
                self._send(200, "{}", "application/json")
            else:
                self._send(404, "{}", "application/json")

        def log_message(self, *args: object) -> None:
            pass

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{httpd.server_address[1]}", hits
    httpd.shutdown()


@pytest.fixture
async def core(settings, db):
    app = LeanQA(settings, db)
    yield app
    await app.shutdown()


EXPLORE = "name: Explore\nsteps:\n  - crawl: {max_pages: 12, audits: [], use_routes: false}\n"


async def run(core: LeanQA, project_id: str, *scenarios: str, answers: list | None = None) -> tuple[dict, list]:
    """Run, answering sign-in requests from ``answers`` in order (None = continue without)."""
    asked: list[dict] = []
    queue = core.hub.subscribe() if answers is not None else None

    async def answer() -> None:
        while queue is not None:
            event = await queue.get()
            if event["type"] == "signin.request":
                asked.append(event["request"])
                reply = answers.pop(0) if answers else None
                core.answer_credentials(event["request"]["id"], reply)

    task = asyncio.create_task(answer())
    try:
        started = await core.start_run(project_id, scenarios=[Scenario.from_yaml(s) for s in scenarios],
                                       options={"auto_approve": True})
        await core.wait_run(started["id"], timeout=180)
    finally:
        task.cancel()
        if queue is not None:
            core.hub.unsubscribe(queue)
    return core.run_detail(started["id"]), asked


def _covered(detail: dict, core: LeanQA, path: str) -> bool:
    project = core.project(detail["project_id"])
    return any(entry["url"].endswith(path) for entry in (project["analysis"] or {}).get("sitemap", []))


async def test_signs_in_with_details_from_the_project_settings(core):
    for url, hits in site():
        project = await core.create_project(base_url=url, settings={"signin": {"identifier": USER,
                                                                               "password": PASSWORD}})
        detail, _ = await run(core, project["id"], EXPLORE,
                              "name: Page B\nsteps:\n  - goto: /app/b\n  - expect_text: Page /app/b\n")
        logins = hits["login"]
    assert detail["status"] != "error", detail["error"]
    assert detail["summary"]["signed_in"] is True
    assert logins == 1  # signed in once, then the session was reused
    for path in PROTECTED:
        assert _covered(detail, core, path), path
    assert not any(i["kind"] == "coverage" for i in detail["issues"]), [i["title"] for i in detail["issues"]]
    assert all(r["status"] == "passed" for r in detail["results"]), [(r["name"], r["error"]) for r in detail["results"]]


async def test_asks_for_missing_details_once_and_continues(core):
    for url, _hits in site():
        project = await core.create_project(base_url=url)
        detail, asked = await run(core, project["id"], EXPLORE,
                                  answers=[{"identifier": USER, "password": PASSWORD}])
    # The first wall is the email + password page; the /spa area has its own phone sign-in, asked about later.
    assert sorted(f["kind"] for f in asked[0]["fields"]) == ["identifier", "password"]
    assert asked[0]["fields"][0]["label"] == "Email"
    assert detail["summary"]["signed_in"] is True
    assert _covered(detail, core, "/app/c")
    stored = core.project(project["id"])["settings"]
    assert "signin" not in stored  # nothing is written to disk unless the user asks for it


async def test_phone_then_one_time_code_without_a_form_element(core):
    for url, hits in site():
        project = await core.create_project(base_url=url + "/spa/a")
        detail, asked = await run(core, project["id"], EXPLORE,
                                  answers=[{"identifier": "09120000000"}, {"otp": CODE}])
        sent, verified = list(hits["sent"]), list(hits["verify"])
    assert [[f["kind"] for f in r["fields"]] for r in asked] == [["identifier"], ["otp"]]
    assert asked[0]["fields"][0]["label"] == "Phone number"
    assert sent == ["09120000000"] and verified == [CODE]
    assert detail["summary"]["signed_in"] is True
    assert _covered(detail, core, "/spa/b")


async def test_pwa_code_in_a_transparent_input_that_submits_itself(core):
    for url, hits in site():
        project = await core.create_project(base_url=url + "/pwa/home")
        detail, asked = await run(core, project["id"], EXPLORE,
                                  answers=[{"identifier": "09121112233"}, {"otp": PWA_CODE}])
        sent, verified, resent = list(hits["sent"]), list(hits["verify"]), hits.get("resend", 0)
    assert [[f["kind"] for f in r["fields"]] for r in asked] == [["identifier"], ["otp"]]
    assert sent == ["09121112233"] and verified == [PWA_CODE] and resent == 0
    assert detail["summary"]["signed_in"] is True
    assert _covered(detail, core, "/pwa/profile")


async def test_page_after_sign_in_with_a_code_field_is_not_another_step(core):
    for url, hits in site():
        project = await core.create_project(base_url=url + "/pwa2/prep")
        detail, asked = await run(core, project["id"], EXPLORE,
                                  answers=[{"identifier": "09121112233"}, {"otp": PWA_CODE}, {"otp": "000000"}])
        verified = list(hits["verify"])
    assert [[f["kind"] for f in r["fields"]] for r in asked] == [["identifier"], ["otp"]]
    assert verified == [PWA_CODE]
    assert detail["summary"]["signed_in"] is True
    codes = [n["code"] for n in detail["summary"]["notices"]]
    assert "signin-too-many-prompts" not in codes and "session-lost" not in codes, codes


async def test_wrong_password_is_tried_twice_at_most_and_never_shown(core):
    for url, hits in site():
        project = await core.create_project(base_url=url)
        wrong = {"identifier": USER, "password": "not-the-password-xyz"}
        detail, asked = await run(core, project["id"], EXPLORE, answers=[dict(wrong), dict(wrong), dict(wrong)])
        logins = hits["login"]
    assert logins == 2 and len(asked) == 2
    assert detail["summary"]["signed_in"] is False
    gap = [i for i in detail["issues"] if i["kind"] == "coverage"]
    assert gap and "refused" in gap[0]["description"]
    events = json.dumps(core.db.query("SELECT * FROM events WHERE run_id = ?", [detail["id"]]), ensure_ascii=False)
    assert "not-the-password-xyz" not in events + json.dumps(detail, ensure_ascii=False, default=str)


async def test_continuing_without_details_reports_what_was_not_tested(core):
    for url, hits in site():
        project = await core.create_project(base_url=url)
        detail, asked = await run(core, project["id"], EXPLORE, answers=[None])
        logins = hits["login"]
    assert len(asked) == 1 and logins == 0
    gap = [i for i in detail["issues"] if i["kind"] == "coverage"]
    assert gap and "No sign-in details were given" in gap[0]["description"]


async def test_a_lone_login_link_does_not_ask_for_a_password(core):
    """Nothing is protected on this path: the home page just links to /login. Nobody should be asked."""
    for url, _hits in site():
        project = await core.create_project(base_url=url)
        detail, asked = await run(core, project["id"],
                                  "name: Home\nsteps:\n  - crawl: {max_pages: 2, depth: 0, audits: [], "
                                  "use_routes: false, start: [/login]}\n", answers=[])
    assert asked == [] and detail["status"] != "error"


# --- recognising sign-in screens (no browser, no AI) -----------------------------------------------------
def _field(kind: str, type_: str = "text", label: str = "") -> dict:
    return {"kind": kind, "selector": f"#{kind}{type_}", "type": type_, "label": label, "maxlength": 0, "top": 0}


def test_classify_password_form_is_a_sign_in():
    data = {"fields": [_field("identifier", "email"), _field("password", "password")], "other": 0,
            "submit": {"text": "Continue"}}
    screen, ambiguous = classify(data, "http://x/anything", redirected=False)
    assert screen is not None and screen.kinds == ["identifier", "password"] and not ambiguous


def test_classify_newsletter_box_is_not_a_sign_in():
    data = {"fields": [_field("identifier", "email", "your email")], "other": 0, "submit": {"text": "Subscribe"},
            "heading": "Stay in touch", "title": "Home"}
    assert classify(data, "http://x/", redirected=False) == (None, False)


def test_classify_sign_up_and_long_forms_are_not_sign_ins():
    assert classify({"signup": True, "fields": []}, "http://x/register", redirected=False) == (None, False)
    contact = {"fields": [_field("identifier", "tel", "phone")], "other": 4, "submit": {"text": "Send"}}
    assert classify(contact, "http://x/login", redirected=True) == (None, False)


def test_classify_phone_screen_needs_two_signals_or_asks():
    data = {"fields": [_field("identifier", "tel", "mobile")], "other": 0, "submit": {"text": "Next"},
            "heading": "", "title": ""}
    assert classify(data, "http://x/pwa/login", redirected=True)[0] is not None
    assert classify(data, "http://x/pwa/login", redirected=False) == (None, True)  # unclear: ask a model
    assert classify(data, "http://x/author/1", redirected=False) == (None, False)


async def test_router_says_why_no_model_helped(settings, db):
    router = AiRouter(settings.model_copy(update={"ai_mode": "minimal"}), db)
    assert await router.ask_json("detect_signin", "q?", run_id="r") is None
    assert "no text model is configured" in router.explain_failure("r")

    def reply(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"choices": [{"message": {"content": "I think so"}}],
                                         "usage": {"prompt_tokens": 10, "completion_tokens": 3}})

    db.insert("models", {"name": "tiny", "kind": "text", "base_url": "https://example.test/v1", "api_key": "k",
                         "model": "tiny", "price_in": 0, "price_out": 0, "enabled": True})
    router = AiRouter(settings.model_copy(update={"ai_mode": "minimal"}), db, transport=httpx.MockTransport(reply))
    assert await router.ask_json("detect_signin", "q?", run_id="r") is None
    assert "tiny answered, but not in the requested format" in router.explain_failure("r")


# --- a captcha on the sign-in screen -----------------------------------------------------------------------------
CAPTCHAS = {
    "reCAPTCHA": '<div class="g-recaptcha" style="width:304px;height:78px"></div>',
    "hCaptcha": '<div class="h-captcha" style="width:304px;height:78px"></div>',
    "Cloudflare Turnstile": '<div class="cf-turnstile" style="width:300px;height:65px"></div>',
    "Jetpack Protect math question": '<label>2 + 3 = <input name="jetpack_protect_num"></label>',
    "a human check": "<p>Please prove you are human before signing in.</p>",
}


async def test_each_kind_of_captcha_is_recognised_and_an_invisible_one_is_not():
    from playwright.async_api import async_playwright

    from leanqa.engine.auth import captcha_on

    form = '<form><input name="log"><input type="password" name="pwd"><button>Log in</button></form>'
    async with async_playwright() as pw:
        browser = await pw.chromium.launch()
        page = await browser.new_page()
        for kind, html in CAPTCHAS.items():
            await page.set_content(form + html)
            assert (await captcha_on(page)).startswith(kind), kind
        await page.set_content(form + '<div class="g-recaptcha" style="display:none"></div>')
        assert await captcha_on(page) == ""
        await browser.close()


async def test_a_captcha_on_sign_in_skips_the_roles_scenarios(settings, db, tmp_path):
    import importlib.util
    from pathlib import Path

    path = Path(__file__).parent / "fixtures" / "wp_like" / "server.py"
    spec = importlib.util.spec_from_file_location("wp_like_captcha", path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    module.STATE["captcha"] = True
    httpd = module.make_server(0)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{httpd.server_address[1]}"
    folder = tmp_path / "site"
    folder.mkdir()
    (folder / "leanqa.yml").write_text("""
version: 1
unattended: true
signin:
  preset: wordpress
  roles:
    admin: {identifier_env: WP_USER, password_env: WP_PASSWORD}
audits: {api_access: false}
""", encoding="utf-8")
    core = LeanQA(settings, db)
    try:
        project = await core.create_project(path=str(folder), base_url=url, with_outline=False)
        scenarios = [Scenario.from_yaml(f"name: Admin {n}\nrole: admin\nsteps:\n  - goto: /wp-admin/\n")
                     for n in (1, 2)]
        started = await core.start_run(project["id"], scenarios=scenarios, options={"agent": True},
                                       secrets={"WP_USER": "admin", "WP_PASSWORD": module.ADMIN_PASSWORD})
        await core.wait_run(started["id"], timeout=300)
        detail = core.run_detail(started["id"])
    finally:
        await core.shutdown()
        httpd.shutdown()
    assert [r["status"] for r in detail["results"]] == ["skipped", "skipped"]
    assert all("sign-in blocked by a captcha" in r["error"] for r in detail["results"]), detail["results"]
    assert not any(m == "POST" and p.startswith("/wp-login.php") for m, p in module.REQUESTS)  # never tried
