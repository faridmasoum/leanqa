/*
 * HUD: the "LeanQA is testing" bar along the bottom of the page while a run uses this window.
 *
 * It shows what the run is doing and how far it is (a progress bar, the scenario and step, the time left) and
 * offers Pause / Resume, Cancel and Hide. It lives in a closed shadow root on a host outside <body>, is fixed,
 * aria-hidden and ignores the pointer, so it changes neither the layout, nor the accessibility tree, nor what the
 * tests click. Its buttons only take clicks after a person has moved the mouse over the bar for a moment: the test
 * moves the mouse once and clicks at once, so its clicks still go to the page underneath.
 *
 * While the run keeps the window watch-only (setting lock_input), the browser drops the person's mouse and keyboard
 * in this tab, so the buttons cannot be used either: the bar then says so and points to the panel. Pausing the run
 * (in the panel, or by the agent) gives the window back, and Resume / Cancel work here again.
 */
(() => {
  "use strict";

  const SHOW_MS = 4000; // a step result without a run (older engines) shows this long
  const STALE_MS = 15 * 60 * 1000; // a run's bar outlives page loads, but not a run that stopped talking long ago
  const ARM_MOVES = 3; // mouse moves over the bar within ARM_WINDOW_MS make its buttons clickable...
  const ARM_WINDOW_MS = 1200;
  const ARMED_MS = 5000; // ...for this long after the last move
  const CONFIRM_MS = 3500; // Cancel asks to be clicked again within this time
  const ICONS = { running: "▶", passed: "✓", healed: "✓", failed: "✕", skipped: "–", waiting: "⏸", paused: "⏸",
                  finished: "■" };

  const STYLE = `
    .bar {
      all: initial; box-sizing: border-box; display: flex; align-items: center; gap: 10px; width: 100%;
      min-height: 30px; padding: 4px 10px; direction: ltr; text-align: left;
      background: rgba(15, 23, 42, 0.94); color: #f1f5f9; border-top: 2px solid var(--accent);
      box-shadow: 0 -2px 12px rgba(0, 0, 0, 0.25); font: 12px/1.35 system-ui, -apple-system, "Segoe UI", Roboto, sans-serif;
      --accent: #60a5fa;
      pointer-events: none; /* (all: initial would make it catch clicks meant for the page) */
    }
    .bar[data-status=passed], .bar[data-status=finished] { --accent: #22c55e; }
    .bar[data-status=healed] { --accent: #f59e0b; }
    .bar[data-status=failed] { --accent: #ef4444; }
    .bar[data-status=skipped] { --accent: #9ca3af; }
    .bar[data-status=paused] { --accent: #f59e0b; }
    /* Waiting for the person: amber, pulsing, and it stays until the run moves on. */
    .bar[data-status=waiting] { --accent: #f59e0b; font-size: 13px; animation: leanqa-pulse 1.4s ease-in-out infinite; }
    @keyframes leanqa-pulse { 0%, 100% { box-shadow: 0 0 0 0 rgba(245, 158, 11, 0.7); } 50% { box-shadow: 0 0 0 8px rgba(245, 158, 11, 0); } }
    .brand { flex: none; font-weight: 700; color: var(--accent); white-space: nowrap; }
    .dot { display: inline-block; width: 7px; height: 7px; margin-right: 6px; border-radius: 50%; background: var(--accent);
           vertical-align: 1px; animation: leanqa-blink 1.2s ease-in-out infinite; }
    .bar[data-status=paused] .dot, .bar[data-status=finished] .dot { animation: none; }
    @keyframes leanqa-blink { 50% { opacity: 0.25; } }
    .track { flex: none; position: relative; width: 120px; height: 8px; border-radius: 4px; background: rgba(148, 163, 184, 0.3); overflow: hidden; }
    .fill { position: absolute; inset: 0 auto 0 0; width: 0%; background: var(--accent); transition: width 0.4s ease; }
    .percent { flex: none; min-width: 3.2em; font-variant-numeric: tabular-nums; color: #e2e8f0; }
    .what { min-width: 0; flex: 1 1 auto; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; color: #e2e8f0; }
    .bar[data-status=waiting] .what { white-space: normal; }
    .what b { font-weight: 600; color: #fff; }
    .eta { flex: none; color: #94a3b8; white-space: nowrap; font-variant-numeric: tabular-nums; }
    .controls { flex: none; display: flex; gap: 6px; pointer-events: none; }
    button {
      all: initial; box-sizing: border-box; cursor: pointer; padding: 2px 9px; border-radius: 5px;
      border: 1px solid rgba(148, 163, 184, 0.45); color: #f1f5f9; background: rgba(51, 65, 85, 0.7);
      font: 600 11px/18px system-ui, -apple-system, "Segoe UI", Roboto, sans-serif; white-space: nowrap; opacity: 0.55;
      pointer-events: inherit; /* clickable only while .controls is armed */
    }
    .armed button { opacity: 1; }
    .armed button:hover { background: rgba(71, 85, 105, 0.95); }
    button.danger.confirm { background: #b91c1c; border-color: #ef4444; }
    button[hidden], .controls[hidden], .hint[hidden] { display: none; }
    .hint { flex: none; color: #64748b; font-size: 10px; white-space: nowrap; }
    .armed .hint { display: none; }
    .locked .hint { color: #cbd5e1; font-size: 11px; }
  `;

  let host = null;
  let parts = null;
  let hideTimer = 0;
  let state = null; // the last message: {run, api, scenario, step, index, total, status, percent, ..., hidden, at}
  let onControl = null; // set by content.js: sends a button press to the service worker
  let armedUntil = 0;
  let moves = [];
  let confirmUntil = 0;

  function build() {
    host = document.createElement("leanqa-hud");
    host.setAttribute("data-leanqa-hud", "");
    host.setAttribute("aria-hidden", "true");
    const fixed = {
      position: "fixed", top: "auto", left: "0", right: "0", bottom: "0", width: "auto", height: "auto",
      "z-index": "2147483647", "pointer-events": "none", contain: "layout paint", margin: "0", padding: "0",
      border: "0", opacity: "1", transform: "none", filter: "none", visibility: "visible", float: "none",
    };
    // No inline `display`: a screenshot hides the HUD with `[data-leanqa-hud] { display: none !important }`.
    for (const [prop, value] of Object.entries(fixed)) host.style.setProperty(prop, value, "important");
    const root = host.attachShadow({ mode: "closed" });
    const style = document.createElement("style");
    style.textContent = STYLE;
    const bar = el("div", "bar");
    const brand = el("span", "brand");
    brand.append(el("span", "dot"), document.createTextNode("LeanQA is testing"));
    const track = el("span", "track");
    const fill = el("span", "fill");
    track.append(fill);
    parts = {
      bar, brand, fill, track,
      percent: el("span", "percent"),
      what: el("span", "what", true),
      eta: el("span", "eta"),
      controls: el("span", "controls"),
      pause: button("Pause", "pause"),
      resume: button("Resume", "resume"),
      cancel: button("Cancel", "cancel", "danger"),
      hide: button("Hide bar", "hide"),
      hint: el("span", "hint"),
    };
    parts.hint.textContent = "move the mouse here to use the buttons";
    parts.controls.append(parts.pause, parts.resume, parts.cancel, parts.hide);
    bar.append(brand, track, parts.percent, parts.what, parts.eta, parts.hint, parts.controls);
    root.append(style, bar);
  }

  function el(tag, className, auto = false) {
    const node = document.createElement(tag);
    node.className = className;
    if (auto) node.dir = "auto";
    return node;
  }

  function button(label, action, extra = "") {
    const node = el("button", extra);
    node.type = "button";
    node.textContent = label;
    node.dataset.action = action;
    node.addEventListener("click", (event) => {
      event.preventDefault();
      event.stopPropagation();
      press(action, node);
    });
    return node;
  }

  function press(action, node) {
    if (!state || !armed() || (parts && parts.bar.classList.contains("locked"))) return;
    if (action === "cancel" && Date.now() > confirmUntil) {
      confirmUntil = Date.now() + CONFIRM_MS; // a second click within a few seconds cancels; no browser dialog
      node.classList.add("confirm");
      node.textContent = "Click again to cancel";
      setTimeout(() => { if (Date.now() >= confirmUntil) resetCancel(); }, CONFIRM_MS + 50);
      return;
    }
    resetCancel();
    if (action === "hide") {
      state = { ...state, hidden: true, hiddenByPerson: true };
      render();
    } else if (action === "pause") {
      state = { ...state, status: "paused", paused: "user:bar" };
      render();
    }
    if (onControl) onControl({ action, run: state.run, api: state.api });
  }

  function resetCancel() {
    confirmUntil = 0;
    if (parts) {
      parts.cancel.classList.remove("confirm");
      parts.cancel.textContent = "Cancel";
    }
  }

  /* A person, not the test, is pointing at the bar: several moves over it within a short time. */
  function armed() {
    return Date.now() < armedUntil;
  }

  function onMove(event) {
    if (!host || !host.isConnected || !parts || !state || !state.run) return;
    const rect = parts.bar.getBoundingClientRect();
    if (event.clientY < rect.top || event.clientY > rect.bottom || event.clientX < rect.left || event.clientX > rect.right) {
      return;
    }
    const now = Date.now();
    moves = moves.filter((t) => now - t < ARM_WINDOW_MS);
    moves.push(now);
    if (moves.length >= ARM_MOVES) {
      const first = !armed();
      armedUntil = now + ARMED_MS;
      if (first) applyArmed();
      setTimeout(applyArmed, ARMED_MS + 50);
    }
  }
  window.addEventListener("mousemove", onMove, { capture: true, passive: true });

  function applyArmed() {
    if (!parts) return;
    const on = armed();
    parts.bar.classList.toggle("armed", on);
    // Only the buttons ever take the pointer, and only while armed.
    parts.controls.style.pointerEvents = on ? "auto" : "none";
    if (!on) resetCancel();
  }

  function attach() {
    if (!host) build();
    const parent = document.documentElement;
    if (parent && host.parentNode !== parent) parent.appendChild(host);
  }

  /* Hidden means detached: no node in the page at all. */
  function detach() {
    if (host) host.remove();
  }

  const text = (value, max) => (value == null ? "" : String(value)).slice(0, max);
  const int = (value) => (Number.isFinite(Number(value)) ? Math.max(0, Math.floor(Number(value))) : 0);

  function duration(seconds) {
    const s = Math.round(seconds);
    if (s < 90) return `${s}s`;
    const m = Math.floor(s / 60);
    return m < 60 ? `${m}m${String(s % 60).padStart(2, "0")}s` : `${Math.floor(m / 60)}h${String(m % 60).padStart(2, "0")}m`;
  }

  const WHO = { "user:bar": "you (this bar)", "user:panel": "the LeanQA panel", "user:window_closed": "closing the window",
                agent: "the coding agent", user: "a person" };

  function render() {
    if (!state || state.hidden) {
      detach();
      return;
    }
    attach();
    const status = ICONS[state.status] ? state.status : "running";
    const live = !!state.run;
    parts.bar.dataset.status = status;
    parts.brand.lastChild.textContent = status === "paused" ? "LeanQA paused" : status === "finished"
      ? "LeanQA finished" : status === "waiting" ? "LeanQA is waiting" : "LeanQA is testing";
    const hasPercent = state.percent !== undefined && state.percent !== null && state.percent !== "";
    parts.track.hidden = !hasPercent;
    parts.percent.hidden = !hasPercent;
    if (hasPercent) {
      const percent = Math.min(100, int(state.percent));
      parts.fill.style.width = `${percent}%`;
      parts.percent.textContent = `${percent}%`;
    }
    // What is happening: "Scenario 2/5 Checkout · step 3/8: click “Pay”".
    parts.what.textContent = "";
    if (status === "paused") {
      parts.what.append(`Paused by ${WHO[state.paused] || "a person"}. `);
    }
    if (state.scenario) {
      const b = document.createElement("b");
      b.textContent = state.scenario_total ? `Scenario ${int(state.scenario_index)}/${int(state.scenario_total)} · ${state.scenario}`
        : state.scenario;
      parts.what.append(b);
    }
    const step = status === "waiting" ? state.step
      : [state.total ? `step ${int(state.index)}/${int(state.total)}` : "", state.step].filter(Boolean).join(": ");
    if (step) parts.what.append(document.createTextNode((state.scenario ? " · " : "") + step));
    if (!state.scenario && !step && state.phase) parts.what.append(document.createTextNode(state.phase));
    const eta = Number(state.eta_s);
    parts.eta.textContent = status !== "paused" && Number.isFinite(eta) && state.eta_s !== null && eta > 0
      ? `about ${duration(eta)} left` : "";
    // Buttons only for a live run the server can be reached for, and not while the window is watch-only (the
    // browser drops the person's clicks then, these included).
    const locked = !!state.locked && status !== "paused" && status !== "finished";
    const controls = live && !!state.api && status !== "finished" && !locked;
    parts.controls.hidden = !controls;
    parts.hint.hidden = !controls && !locked;
    parts.hint.textContent = locked ? "view only · pause or cancel in the LeanQA panel"
      : "move the mouse here to use the buttons";
    parts.bar.classList.toggle("locked", locked);
    parts.pause.hidden = status === "paused";
    parts.resume.hidden = status !== "paused";
    applyArmed();
  }

  function scheduleHide(ms) {
    clearTimeout(hideTimer);
    hideTimer = setTimeout(detach, Math.max(0, ms));
  }

  const lasting = (s) => !!s && !!s.run && s.status !== "finished";

  /**
   * Apply a HUD message from the page. Returns the state to persist.
   * @param {object} data the posted message ({run, api, scenario, step, index, total, status, percent, ...} or {hidden})
   */
  function update(data) {
    const now = Date.now();
    if (typeof data.hidden === "boolean" && data.scenario === undefined && data.step === undefined &&
        data.percent === undefined) {
      if (!state) return null;
      state = { ...state, hidden: data.hidden || !!state.hiddenByPerson };
      if (!data.hidden) state.at = now;
    } else {
      const run = /^[a-f0-9]{6,32}$/.test(String(data.run || "")) ? String(data.run) : "";
      const api = /^http:\/\/(127\.0\.0\.1|localhost)(:\d{2,5})?$/.test(String(data.api || "")) ? String(data.api) : "";
      const sameRun = state && state.run && state.run === run;
      const next = {
        run, api, scenario: text(data.scenario, 300), step: text(data.step, 300), index: int(data.index),
        total: int(data.total), status: text(data.status, 20), phase: text(data.phase, 60),
        scenario_index: int(data.scenario_index), scenario_total: int(data.scenario_total),
        percent: data.percent === undefined || data.percent === null ? (sameRun ? state.percent : undefined) : int(data.percent),
        eta_s: data.eta_s === undefined ? null : data.eta_s, paused: text(data.paused, 40),
        locked: data.locked === undefined ? (sameRun && !!state.locked) : data.locked === true,
        hiddenByPerson: sameRun && !!state.hiddenByPerson, at: now,
      };
      // A message with only progress keeps the scenario and step it does not repeat.
      if (sameRun && data.scenario === undefined) {
        for (const key of ["scenario", "step", "index", "total", "scenario_index", "scenario_total"]) next[key] = state[key];
        if (data.status === undefined) next.status = state.status;
      }
      if (next.paused && next.status !== "waiting") next.status = "paused";
      next.hidden = data.hidden === true || next.hiddenByPerson;
      state = next;
    }
    render();
    if (state.status === "waiting" || lasting(state)) clearTimeout(hideTimer); // stays until the run moves on
    else if (!state.hidden) scheduleHide(SHOW_MS);
    return state;
  }

  /* Re-show the state saved by the previous document of this tab: a live run's bar stays, a step result finishes
     its few seconds. */
  function restore(saved) {
    if (!saved || typeof saved.at !== "number") return;
    if (state && state.at > saved.at) return;
    const show = (fn) => (document.documentElement ? fn() : document.addEventListener("DOMContentLoaded", fn, { once: true }));
    if ((saved.status === "waiting" || lasting(saved)) && Date.now() - saved.at < STALE_MS) {
      state = saved;
      show(render);
      return;
    }
    const left = SHOW_MS - (Date.now() - saved.at);
    if (left <= 0) return;
    state = saved;
    show(() => { render(); if (!state.hidden) scheduleHide(SHOW_MS - (Date.now() - state.at)); });
  }

  const contains = (node) => !!host && (node === host || (node instanceof Node && host.contains(node)));

  function setControlHandler(fn) {
    onControl = typeof fn === "function" ? fn : null;
  }

  globalThis.LeanQAHud = Object.freeze({ update, restore, contains, setControlHandler, SHOW_MS, STALE_MS });
})();
