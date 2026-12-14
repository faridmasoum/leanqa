/*
 * Service worker: keeps the recording and the last HUD state of each tab in chrome.storage.session,
 * so both survive page loads, closing the popup and the worker being stopped. It also sends the test bar's buttons
 * (pause, resume, cancel, hide) to the local LeanQA server.
 */
"use strict";

const HUD_MS = 4000;
const HUD_STALE_MS = 15 * 60 * 1000;
const CAUSE_MS = 5000; // a navigation starting this soon after a recorded click/press was caused by it
const CAUSES = new Set(["click", "dblclick", "press", "select", "check", "uncheck"]);

const emptyRecording = () => ({
  active: false, tabId: null, origin: "", name: "Recorded scenario", steps: [], path: "", lastCauseAt: 0,
});

// Every state change goes through this queue, so messages arriving together never overwrite each other.
let queue = Promise.resolve();
function serial(task) {
  const run = queue.then(task, task);
  queue = run.catch(() => {});
  return run;
}

async function loadRecording() {
  const { recording } = await chrome.storage.session.get("recording");
  return { ...emptyRecording(), ...(recording || {}) };
}

const saveRecording = (recording) => chrome.storage.session.set({ recording });

function sendToTab(tabId, message) {
  return chrome.tabs.sendMessage(tabId, message, { frameId: 0 }).catch(() => null);
}

const targetKey = (target) => JSON.stringify(target || {});

function appendStep(recording, step) {
  const steps = recording.steps;
  const last = steps[steps.length - 1];
  if (step.action === "fill" && last && last.action === "fill" && targetKey(last.target) === targetKey(step.target)) {
    steps[steps.length - 1] = step; // the same field edited again: keep the final value
    return;
  }
  if (step.action === "dblclick") {
    // A double click also fires two clicks: fold them into the dblclick.
    for (let i = 0; i < 2; i += 1) {
      const prev = steps[steps.length - 1];
      if (prev && prev.action === "click" && targetKey(prev.target) === targetKey(step.target) && step.at - prev.at < 1000) {
        steps.pop();
      }
    }
  }
  if (step.action === "goto" && last && last.action === "goto" && last.value === step.value) return;
  steps.push(step);
}

function cleanStep(raw) {
  const allowed = new Set(["goto", "click", "dblclick", "fill", "select", "check", "uncheck", "press", "reload",
    "expect_text", "expect_url"]);
  if (!raw || !allowed.has(raw.action)) return null;
  const step = { action: raw.action, at: Number(raw.at) || Date.now() };
  if (raw.target && typeof raw.target === "object") step.target = raw.target;
  if (raw.value !== undefined) step.value = String(raw.value);
  if (raw.password) step.password = true;
  return step;
}

// ------------------------------------------------------------------ handlers

const API = /^http:\/\/(127\.0\.0\.1|localhost)(:\d{2,5})?$/;
const RUN = /^[a-f0-9]{6,32}$/;

async function post(url, method, body) {
  const response = await fetch(url, {
    method, headers: { "Content-Type": "application/json", Accept: "application/json" }, body: JSON.stringify(body),
  });
  return { ok: response.ok, status: response.status };
}

const handlers = {
  /* A button of the test bar: only to the local LeanQA server, only for a run id. */
  async control(message, sender) {
    if (!sender.tab || sender.frameId !== 0) return { ok: false };
    const api = String(message.api || "");
    const run = String(message.run || "");
    if (!API.test(api) || !RUN.test(run)) return { ok: false, error: "not a LeanQA run" };
    switch (message.action) {
      case "pause":
      case "resume":
      case "cancel":
        return post(`${api}/api/runs/${run}/${message.action}`, "POST", { by: "bar" });
      case "hide": {
        // Hidden for this run at once, and for later runs through the setting (the panel can show it again).
        const key = "hud:" + sender.tab.id;
        const stored = (await chrome.storage.session.get(key))[key];
        if (stored) await chrome.storage.session.set({ [key]: { ...stored, hidden: true, hiddenByPerson: true } });
        return post(`${api}/api/runs/${run}/hide-bar`, "POST", { by: "bar" });
      }
      default:
        return { ok: false };
    }
  },

  async hud(message, sender) {
    if (!sender.tab) return { ok: false };
    await chrome.storage.session.set({ ["hud:" + sender.tab.id]: message.state });
    return { ok: true };
  },

  async page(message, sender) {
    const tabId = sender.tab && sender.tab.id;
    if (tabId == null) return {};
    const key = "hud:" + tabId;
    const stored = (await chrome.storage.session.get(key))[key];
    // A live run's bar (or a wait for the person) stays across page loads; a step result only for a few seconds.
    const lasting = stored && (stored.status === "waiting" || (stored.run && stored.status !== "finished"));
    const hud = stored && Date.now() - stored.at < (lasting ? HUD_STALE_MS : HUD_MS) ? stored : null;

    const recording = await loadRecording();
    const mine = recording.active && recording.tabId === tabId && sender.frameId === 0;
    if (mine) {
      const caused = recording.lastCauseAt && message.navStart - recording.lastCauseAt < CAUSE_MS &&
        message.navStart >= recording.lastCauseAt - 1000;
      if (!caused) {
        if (message.navType === "reload") appendStep(recording, { action: "reload", at: Date.now() });
        else if (message.path !== recording.path || message.navType === "back_forward") {
          appendStep(recording, { action: "goto", value: message.path, at: Date.now() });
        }
      }
      recording.path = message.path;
      await saveRecording(recording);
    }
    return { hud, recording: mine };
  },

  async step(message, sender) {
    const recording = await loadRecording();
    if (!recording.active || !sender.tab || recording.tabId !== sender.tab.id || sender.frameId !== 0) return { ok: false };
    const step = cleanStep(message.step);
    if (!step) return { ok: false };
    appendStep(recording, step);
    if (CAUSES.has(step.action)) recording.lastCauseAt = step.at;
    await saveRecording(recording);
    return { ok: true };
  },

  async get() {
    return { recording: await loadRecording() };
  },

  async start(message) {
    const tabId = Number(message.tabId);
    const hello = await sendToTab(tabId, { kind: "hello" });
    if (!hello || !hello.ok) {
      return { ok: false, error: "This page cannot be recorded. Recording works on http(s) pages; reload the page and try again." };
    }
    const previous = await loadRecording();
    if (previous.active && previous.tabId !== tabId) await sendToTab(previous.tabId, { kind: "recording", active: false });
    const recording = {
      ...emptyRecording(),
      name: previous.name || emptyRecording().name,
      active: true,
      tabId,
      origin: hello.origin,
      path: hello.path,
      steps: [{ action: "goto", value: hello.path, at: Date.now() }],
    };
    await saveRecording(recording);
    await sendToTab(tabId, { kind: "recording", active: true });
    return { ok: true, recording };
  },

  async stop() {
    const recording = await loadRecording();
    if (recording.tabId != null) await sendToTab(recording.tabId, { kind: "recording", active: false });
    recording.active = false;
    await saveRecording(recording);
    return { ok: true, recording };
  },

  async clear() {
    const recording = await loadRecording();
    if (recording.active && recording.tabId != null) await sendToTab(recording.tabId, { kind: "recording", active: false });
    const fresh = { ...emptyRecording(), name: recording.name };
    await saveRecording(fresh);
    return { ok: true, recording: fresh };
  },

  async remove(message) {
    const recording = await loadRecording();
    recording.steps.splice(Number(message.index), 1);
    await saveRecording(recording);
    return { ok: true, recording };
  },

  async rename(message) {
    const recording = await loadRecording();
    recording.name = String(message.name || "").slice(0, 200);
    await saveRecording(recording);
    return { ok: true };
  },

  async checkText() {
    const recording = await loadRecording();
    if (!recording.active) return { ok: false, error: "Start recording first." };
    const answer = await sendToTab(recording.tabId, { kind: "pick-text" });
    if (!answer) return { ok: false, error: "The recorded page is not reachable." };
    return { ok: true, result: answer.result };
  },

  async checkUrl() {
    const recording = await loadRecording();
    if (!recording.active) return { ok: false, error: "Start recording first." };
    const answer = await sendToTab(recording.tabId, { kind: "location" });
    if (!answer) return { ok: false, error: "The recorded page is not reachable." };
    appendStep(recording, { action: "expect_url", value: answer.path, at: Date.now() });
    await saveRecording(recording);
    return { ok: true };
  },
};

chrome.runtime.onMessage.addListener((message, sender, reply) => {
  const handler = message && Object.prototype.hasOwnProperty.call(handlers, message.kind) && handlers[message.kind];
  if (!handler) return false;
  // Content scripts may only report HUD state, page loads and steps; the rest is for extension pages.
  const fromExtensionPage = sender.id === chrome.runtime.id && String(sender.url || "").startsWith(chrome.runtime.getURL(""));
  if (!fromExtensionPage && !["hud", "page", "step", "control"].includes(message.kind)) return false;
  serial(() => handler(message, sender))
    .then(reply)
    .catch((error) => reply({ ok: false, error: String(error && error.message ? error.message : error) }));
  return true;
});

chrome.tabs.onRemoved.addListener((tabId) => {
  serial(async () => {
    await chrome.storage.session.remove("hud:" + tabId);
    const recording = await loadRecording();
    if (recording.active && recording.tabId === tabId) {
      recording.active = false;
      await saveRecording(recording);
    }
  });
});
