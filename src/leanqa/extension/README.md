# LeanQA Companion (Chrome extension)

Optional companion for LeanQA. Plain JavaScript, no build step, no remote code, no requests except to your
own LeanQA panel. LeanQA side-loads this folder automatically when it starts Chromium for a test run; tests
work without it.

## What it does

**HUD.** While LeanQA runs a test, a small card in the bottom-right corner shows the scenario, `step i/n`,
the step and its status. It sits in a closed shadow root on an element marked `data-leanqa-hud`, is
`position: fixed`, `pointer-events: none` and `aria-hidden="true"`, so it does not change the layout, the
accessibility tree or what the tests click. It hides itself 4 seconds after the last update. The page side
of the protocol:

```js
window.postMessage({source: "leanqa", type: "hud", scenario, step, index, total, status}, "*");
window.postMessage({source: "leanqa", type: "hud", hidden: true}, "*");   // hide now (e.g. before a screenshot)
window.postMessage({source: "leanqa", type: "hud", hidden: false}, "*");  // show again
```

While a run keeps the window watch-only (`locked: true`, setting `lock_input`), the browser drops the person's
mouse and keyboard in the tab, so the bar shows "view only" instead of its buttons; pausing the run in the panel
brings them back.

While hidden, the HUD element is removed from the page. The host has no inline `display`, so a screenshot can
also hide it with Playwright's `page.screenshot(style="[data-leanqa-hud]{display:none !important}")`.

**Recorder.** Click the toolbar icon, press *Start recording*, use the site, press *Stop*. Clicks, typed
text (one `fill` per field), selects, checkboxes, Enter and typed-in addresses become LeanQA steps with
semantic targets (`testid`, `role` + `name`, `label`, `placeholder`, `text`, then `css`). *Add check* buttons
add `expect_text` and `expect_url`. Passwords are never stored: they are recorded as `"<password>"`.
Copy the YAML, or save it straight into a LeanQA project with *Save to LeanQA*.

To install by hand: `chrome://extensions` → Developer mode → *Load unpacked* → this folder.

## Permissions

| Permission | Why |
| --- | --- |
| `storage` | Keeps the recording and the last HUD state per tab in `chrome.storage.session` (cleared when the browser closes), and the panel URL in `chrome.storage.local`. |
| Content script on `http://*/*`, `https://*/*` | LeanQA tests arbitrary sites, often on local ports. The script draws the HUD and, only in a tab you are recording, listens to your clicks and typing. It does nothing else and sends nothing off the machine. |
| `host_permissions`: `http://127.0.0.1/*`, `http://localhost/*` | Lets the popup read projects from and save scenarios to the LeanQA panel (any port). |

## Files

| File | Role |
| --- | --- |
| `manifest.json` | Manifest V3 declaration. |
| `background.js` | Service worker: recording state, per-tab HUD state, navigation-to-step logic. |
| `content.js` | Content script entry: wires the HUD and recorder to the page and the worker. |
| `hud.js` | The HUD overlay (closed shadow DOM, inline styles). |
| `recorder.js` | Turns user actions into steps. |
| `targets.js` | Chooses the most robust target for an element. |
| `yaml.js` | Steps to scenario YAML (every string double-quoted and escaped). |
| `popup.html`, `popup.js`, `popup.css` | The recorder popup. |
| `icons/` | Toolbar icons. |

## Limits

A page load that starts more than 5 seconds after the last recorded click, Enter or selection is treated as
typed in (or history / reload) and recorded as `goto` (or `reload`); a slow script redirect may be
recorded as an extra `goto`. Only the top frame is recorded (not iframes). File uploads, drag and drop, hovering and typing into
`contenteditable` editors are not recorded; add those steps by hand.
