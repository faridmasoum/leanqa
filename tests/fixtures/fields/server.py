"""Fields that answer as you type, the way real apps build them: a combobox that searches the server and only accepts a
picked entry (it stores an id), a search list with no ARIA at all that reacts to key presses, a country that loads
its states, a <datalist>, a select drawn by a library (select2-like, with an ajax search), a search that only knows
short prefixes, and a plain form. Every answer from /api is slow on purpose, so a tester that does not wait fails."""

from __future__ import annotations

import json
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

STATE: dict[str, list] = {"saved": [], "api": []}
CITIES = {"1": "Tehran", "2": "Tabriz", "3": "Shiraz", "4": "Santiago", "5": "San Diego", "6": "Berlin", "7": "Paris",
          "8": "London", "9": "Lakewood", "10": "Lagos"}
STATES = {"IR": ["Tehran Province", "Fars", "Gilan"], "DE": ["Bavaria", "Saxony"]}
DELAY_S = 0.4


def page(title: str, body: str, script: str = "") -> str:
    return (f"<!doctype html><html lang='en'><head><meta charset='utf-8'><title>{title}</title>"
            "<meta name='viewport' content='width=device-width, initial-scale=1'><style>"
            "body{font-family:sans-serif} .pop{position:absolute;background:#fff;border:1px solid #888;min-width:220px;"
            "z-index:10;margin:0;padding:0;list-style:none} .pop>*{padding:6px;cursor:pointer} .field{position:relative;"
            "margin:12px 0} .err{color:#b00}</style></head><body><nav><a href='/'>Home</a></nav><main>"
            f"<h1>{title}</h1>{body}</main><script>{SAVE}{script}</script></body></html>")


# Every form posts its fields as JSON and shows the server's answer.
SAVE = """
function wireSave(form, page) {
  form.addEventListener('submit', async (e) => {
    e.preventDefault();
    const data = Object.fromEntries(new FormData(form).entries());
    const res = await fetch('/api/save/' + page, { method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(data) });
    const answer = await res.json();
    const out = form.querySelector('.out');
    out.textContent = res.ok ? 'Saved successfully' : answer.error;
    out.className = 'out ' + (res.ok ? 'ok' : 'err');
    for (const name of answer.invalid || []) {
      const f = form.querySelector('[name="' + name + '"]') || form.querySelector('[data-for="' + name + '"]');
      if (f) f.setAttribute('aria-invalid', 'true');
    }
  });
}
function debounce(fn, ms) { let t; return (...a) => { clearTimeout(t); t = setTimeout(() => fn(...a), ms); }; }
"""

INDEX = page("Field lab", """<ul>
<li><a href="/combo">Combobox</a></li><li><a href="/keyup">Products</a></li><li><a href="/cascade">Address</a></li>
<li><a href="/datalist">Colours</a></li><li><a href="/select2">Region</a></li><li><a href="/strict">Branch</a></li>
<li><a href="/plain">Contact</a></li></ul>""")

COMBO = page("Combobox", """
<form id="f"><div class="field"><label for="city">City</label>
<input id="city" name="city_text" role="combobox" aria-autocomplete="list" aria-expanded="false" aria-controls="city-list"
 autocomplete="off" required>
<ul id="city-list" role="listbox" class="pop" hidden></ul><input type="hidden" name="city_id" id="city_id"></div>
<div class="field"><label for="name">Your name</label><input id="name" name="name" required></div>
<button type="submit">Save</button><p class="out" role="status"></p></form>""", """
const input = document.getElementById('city'), list = document.getElementById('city-list'), id = document.getElementById('city_id');
const search = debounce(async () => {
  const q = input.value.trim();
  if (!q) { list.hidden = true; return; }
  const res = await fetch('/api/cities?q=' + encodeURIComponent(q));
  const items = await res.json();
  list.innerHTML = items.length ? items.map((c) => `<li role="option" data-id="${c.id}">${c.name}</li>`).join('')
    : '<li class="empty">No results found</li>';
  list.hidden = false; input.setAttribute('aria-expanded', 'true');
}, 250);
input.addEventListener('input', () => { id.value = ''; search(); });
list.addEventListener('click', (e) => {
  const li = e.target.closest('[role=option]');
  if (!li) return;
  input.value = li.textContent; id.value = li.dataset.id;
  list.hidden = true; input.setAttribute('aria-expanded', 'false');
});
document.addEventListener('mousedown', (e) => { if (!list.contains(e.target) && e.target !== input) list.hidden = true; });
wireSave(document.getElementById('f'), 'combo');""")

KEYUP = page("Products", """
<form id="f"><div class="field"><label for="product">Product</label><input id="product" name="product_text" required>
<div class="results"></div><input type="hidden" name="product_id" id="product_id"></div>
<div class="field"><label for="qty">Quantity</label><input id="qty" name="qty" type="number" min="1" max="9" required></div>
<button type="submit">Add to order</button><p class="out"></p></form>""", """
const input = document.getElementById('product'), box = document.querySelector('.results'), id = document.getElementById('product_id');
// Only key releases start the search (an old jQuery plugin): a value set without keys finds nothing.
input.addEventListener('keyup', debounce(async () => {
  const res = await fetch('/api/products?q=' + encodeURIComponent(input.value));
  const items = await res.json();
  box.innerHTML = '<div class="pop">' + items.map((p) => `<div class="item" data-id="${p.id}">${p.name}</div>`).join('') + '</div>';
}, 200));
input.addEventListener('input', () => { id.value = ''; });
box.addEventListener('click', (e) => {
  const item = e.target.closest('.item');
  if (!item) return;
  input.value = item.textContent; id.value = item.dataset.id; box.innerHTML = '';
});
// Closes when the person clicks elsewhere, like every such list.
document.addEventListener('mousedown', (e) => { if (!box.contains(e.target) && e.target !== input) box.innerHTML = ''; });
wireSave(document.getElementById('f'), 'keyup');""")

CASCADE = page("Address", """
<form id="f"><div class="field"><label for="country">Country</label><select id="country" name="country" required>
<option value="">Select a country</option><option value="IR">Iran</option><option value="DE">Germany</option></select></div>
<div class="field"><label for="state">State</label><select id="state" name="state" required>
<option value="">Select a state</option></select></div>
<button type="submit">Save address</button><p class="out"></p></form>""", """
const country = document.getElementById('country'), state = document.getElementById('state');
country.addEventListener('change', async () => {
  state.innerHTML = '<option value="">Loading…</option>';
  const res = await fetch('/api/states?country=' + country.value);
  const items = await res.json();
  state.innerHTML = '<option value="">Select a state</option>' + items.map((s) => `<option>${s}</option>`).join('');
});
wireSave(document.getElementById('f'), 'cascade');""")

DATALIST = page("Colours", """
<form id="f"><div class="field"><label for="colour">Colour</label><input id="colour" name="colour" list="colours" required>
<datalist id="colours"><option value="Red"><option value="Green"><option value="Blue"></datalist></div>
<button type="submit">Save colour</button><p class="out"></p></form>""", """
wireSave(document.getElementById('f'), 'datalist');""")

# A select hidden and drawn by a library, like select2/selectWoo with an ajax source that needs a search first.
SELECT2 = page("Region", """
<form id="f"><div class="field"><label for="region">Region</label>
<select id="region" name="region" class="select2-hidden-accessible" style="position:absolute;width:1px;height:1px;opacity:0;clip:rect(0 0 0 0)" tabindex="-1" required>
<option value="">Select a region</option></select><span class="select2 select2-container" style="display:inline-block;width:240px">
<span class="select2-selection" role="combobox" tabindex="0" style="display:block;border:1px solid #888;padding:6px">Select a region</span></span></div>
<button type="submit">Save region</button><p class="out"></p></form>""", """
const select = document.getElementById('region'), shown = document.querySelector('.select2-selection');
let drop = null;
const close = () => { if (drop) drop.remove(); drop = null; };
shown.addEventListener('click', () => {
  if (drop) return close();
  drop = document.createElement('span');
  drop.className = 'select2-container select2-container--open';
  const r = shown.getBoundingClientRect();
  drop.style.cssText = `position:absolute;top:${r.bottom + scrollY}px;left:${r.left}px;width:240px;background:#fff;border:1px solid #888`;
  drop.innerHTML = '<input class="select2-search__field" style="width:220px"><ul class="select2-results__options">'
    + '<li class="select2-results__option select2-results__message">Please enter 1 or more characters</li></ul>';
  document.body.appendChild(drop);
  const search = drop.querySelector('input'), ul = drop.querySelector('ul');
  search.focus();
  search.addEventListener('input', debounce(async () => {
    ul.innerHTML = '<li class="select2-results__option select2-results__message">Searching…</li>';
    const res = await fetch('/api/regions?q=' + encodeURIComponent(search.value));
    const items = await res.json();
    ul.innerHTML = items.map((x) => `<li class="select2-results__option" role="option" data-v="${x}">${x}</li>`).join('');
  }, 250));
  ul.addEventListener('mouseup', (e) => {
    const li = e.target.closest('[data-v]');
    if (!li) return;
    select.innerHTML = `<option value="${li.dataset.v}" selected>${li.dataset.v}</option>`;
    select.dispatchEvent(new Event('change', { bubbles: true }));
    shown.textContent = li.dataset.v;
    close();
  });
});
wireSave(document.getElementById('f'), 'select2');""")

# Knows branches by their first letters only: a full made-up name finds nothing.
STRICT = page("Branch", """
<form id="f"><div class="field"><label for="branch">Branch city</label>
<input id="branch" name="branch_text" role="combobox" aria-autocomplete="list" aria-controls="branch-list" autocomplete="off" required>
<ul id="branch-list" role="listbox" class="pop" hidden></ul><input type="hidden" name="branch_id" id="branch_id"></div>
<button type="submit">Choose branch</button><p class="out"></p></form>""", """
const input = document.getElementById('branch'), list = document.getElementById('branch-list'), id = document.getElementById('branch_id');
input.addEventListener('input', debounce(async () => {
  id.value = '';
  const res = await fetch('/api/branches?q=' + encodeURIComponent(input.value.trim()));
  const items = await res.json();
  list.innerHTML = items.length ? items.map((c) => `<li role="option" data-id="${c.id}">${c.name}</li>`).join('')
    : '<li>No results found</li>';
  list.hidden = false;
}, 250));
list.addEventListener('click', (e) => {
  const li = e.target.closest('[role=option]');
  if (!li) return;
  input.value = li.textContent; id.value = li.dataset.id; list.hidden = true;
});
document.addEventListener('mousedown', (e) => { if (!list.contains(e.target) && e.target !== input) list.hidden = true; });
wireSave(document.getElementById('f'), 'strict');""")

PLAIN = page("Contact", """
<form id="f"><div class="field"><label for="n">Name</label><input id="n" name="name" required></div>
<div class="field"><label for="e">Email</label><input id="e" name="email" type="email" required></div>
<div class="field"><label for="m">Message</label><textarea id="m" name="message" required></textarea></div>
<button type="submit">Send message</button><p class="out"></p></form>""", """
wireSave(document.getElementById('f'), 'plain');""")

PAGES = {"/": INDEX, "/combo": COMBO, "/keyup": KEYUP, "/cascade": CASCADE, "/datalist": DATALIST,
         "/select2": SELECT2, "/strict": STRICT, "/plain": PLAIN}
REQUIRED = {"combo": ["city_id", "name"], "keyup": ["product_id", "qty"], "cascade": ["country", "state"],
            "datalist": ["colour"], "select2": ["region"], "strict": ["branch_id"], "plain": ["name", "email", "message"]}


def _cities(q: str) -> list[dict[str, str]]:
    return [{"id": k, "name": v} for k, v in CITIES.items() if q and q.lower() in v.lower()][:6]


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args) -> None:
        pass

    def send(self, status: int, body: str, kind: str = "text/html; charset=utf-8") -> None:
        data = body.encode()
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def api(self, payload: object) -> None:
        time.sleep(DELAY_S)
        self.send(200, json.dumps(payload), "application/json")

    def do_GET(self) -> None:
        parts = urlsplit(self.path)
        q = (parse_qs(parts.query).get("q") or [""])[0]
        if parts.path.startswith("/api/"):
            STATE["api"].append(self.path)
        if parts.path in PAGES:
            self.send(200, PAGES[parts.path])
        elif parts.path == "/api/cities":
            self.api(_cities(q))
        elif parts.path == "/api/products":
            self.api([{"id": "p1", "name": f"{q} Pro"}, {"id": "p2", "name": f"{q} Lite"}] if q else [])
        elif parts.path == "/api/states":
            self.api(STATES.get((parse_qs(parts.query).get("country") or [""])[0], []))
        elif parts.path == "/api/regions":
            self.api([f"{q.title()} North", f"{q.title()} South"] if q else [])
        elif parts.path == "/api/branches":
            self.api(_cities(q) if 0 < len(q) <= 3 else [])
        else:
            self.send(404, "<!doctype html><title>Not found</title><h1>Not found</h1>")

    def do_POST(self) -> None:
        parts = urlsplit(self.path)
        raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        if not parts.path.startswith("/api/save/"):
            self.send(404, "{}", "application/json")
            return
        name = parts.path.rsplit("/", 1)[1]
        try:
            data = json.loads(raw or b"{}")
        except ValueError:
            data = None
        if not isinstance(data, dict):
            self.send(400, json.dumps({"error": "Send a JSON object"}), "application/json")
            return
        missing = [k for k in REQUIRED.get(name, []) if not str(data.get(k) or "").strip()]
        if name == "datalist" and data.get("colour") not in ("Red", "Green", "Blue"):
            missing.append("colour")
        if name == "combo" and data.get("city_id") and CITIES.get(data["city_id"]) != data.get("city_text"):
            missing.append("city_id")
        if missing:
            self.send(422, json.dumps({"error": "Please choose " + ", ".join(missing), "invalid": missing}),
                      "application/json")
            return
        STATE["saved"].append({"page": name, **data})
        self.send(200, json.dumps({"ok": True}), "application/json")


def make_server(port: int = 0) -> ThreadingHTTPServer:
    return ThreadingHTTPServer(("127.0.0.1", port), Handler)
