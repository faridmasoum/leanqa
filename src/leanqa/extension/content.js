/*
 * Content script entry point: wires the HUD and the recorder to the page and to the service worker.
 */
(() => {
  "use strict";

  if (window.top !== window || globalThis.__leanqaContent) return;
  globalThis.__leanqaContent = true;

  const hud = globalThis.LeanQAHud;
  const recorder = globalThis.LeanQARecorder;

  function toWorker(message) {
    try {
      return chrome.runtime.sendMessage(message).catch(() => null);
    } catch (e) {
      return Promise.resolve(null); // the extension was reloaded; this page keeps its old script
    }
  }

  // HUD messages are posted by the LeanQA engine (it runs a small script inside the page, see engine/js.py HUD), so the
  // sender is this very window and this page's own origin. A page script can post the same shape, so the message is
  // also checked field by field and hud.update() sanitises what it keeps; anything else is ignored silently.
  const HUD_TEXT = ["run", "api", "project", "phase", "paused", "scenario", "step", "status"];
  const HUD_COUNT = ["scenario_index", "scenario_total", "index", "total"];
  const HUD_FLAG = ["hidden", "locked"];

  // A field the engine has nothing to say for may be absent or null.
  function isHudMessage(data) {
    if (!data || typeof data !== "object" || Array.isArray(data)) return false;
    if (data.source !== "leanqa" || data.type !== "hud") return false;
    for (const key of HUD_TEXT) {
      if (data[key] != null && typeof data[key] !== "string") return false;
    }
    for (const key of HUD_COUNT) {
      if (data[key] != null && !Number.isFinite(data[key])) return false;
    }
    for (const key of HUD_FLAG) {
      if (data[key] != null && typeof data[key] !== "boolean") return false;
    }
    for (const key of ["percent", "eta_s"]) {
      if (data[key] != null && !Number.isFinite(data[key])) return false;
    }
    return true;
  }

  window.addEventListener("message", (event) => {
    if (event.source !== window || event.origin !== location.origin) return;
    if (!isHudMessage(event.data)) return;
    const state = hud.update(event.data);
    if (state) toWorker({ kind: "hud", state });
  });

  recorder.init((step) => toWorker({ kind: "step", step }));

  // The bar's buttons (pause, resume, cancel, hide): the service worker sends them to the LeanQA server.
  hud.setControlHandler((control) => toWorker({ kind: "control", ...control }));

  chrome.runtime.onMessage.addListener((message, _sender, reply) => {
    switch (message && message.kind) {
      case "recording":
        recorder.setActive(!!message.active);
        reply({ ok: true });
        break;
      case "hello":
        reply({ ok: true, origin: location.origin, path: recorder.currentPath() });
        break;
      case "pick-text":
        reply({ ok: true, result: recorder.startPick() });
        break;
      case "location":
        reply({ ok: true, path: recorder.currentPath() });
        break;
      default:
        return false;
    }
    return false;
  });

  // Tell the worker a new document is here: it answers with the HUD state to restore and the recording state.
  const nav = performance.getEntriesByType("navigation")[0];
  toWorker({
    kind: "page",
    path: recorder.currentPath(),
    origin: location.origin,
    navType: nav ? nav.type : "navigate",
    navStart: performance.timeOrigin,
  }).then((answer) => {
    if (!answer) return;
    if (answer.hud) hud.restore(answer.hud);
    recorder.setActive(!!answer.recording);
  });
})();
