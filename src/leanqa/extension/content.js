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

  // HUD messages posted by the LeanQA engine inside the page.
  window.addEventListener("message", (event) => {
    const data = event.data;
    if (event.source !== window || !data || typeof data !== "object") return;
    if (data.source !== "leanqa" || data.type !== "hud") return;
    const state = hud.update(data);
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
