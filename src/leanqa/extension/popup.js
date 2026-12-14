/*
 * Popup: controls the recording (state lives in the service worker), shows the steps and the YAML,
 * and saves the scenario to a LeanQA panel.
 */
"use strict";

const DEFAULT_PANEL = "http://127.0.0.1:7878";
const $ = (id) => document.getElementById(id);

let recording = null;
let yamlEdited = false;
let projects = [];
let tabOrigin = "";

const worker = (message) => chrome.runtime.sendMessage(message);

function showMessage(text, kind = "") {
  const box = $("message");
  box.textContent = text;
  box.className = "message" + (kind ? " " + kind : "");
}

// ------------------------------------------------------------------ recording

async function targetTabId() {
  const fromQuery = Number(new URLSearchParams(location.search).get("tab"));
  if (fromQuery) return fromQuery;
  const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
  return tab ? tab.id : null;
}

function render() {
  const rec = recording || { active: false, steps: [], name: "" };
  $("state").textContent = rec.active ? "Recording" : rec.steps.length ? "Stopped" : "Idle";
  $("state").classList.toggle("on", rec.active);
  $("start").hidden = rec.active;
  $("stop").hidden = !rec.active;
  $("check-text").disabled = !rec.active;
  $("check-url").disabled = !rec.active;
  if (document.activeElement !== $("name")) $("name").value = rec.name || "";

  const list = $("steps");
  list.replaceChildren(...rec.steps.map((step, index) => {
    const item = document.createElement("li");
    const row = document.createElement("div");
    row.className = "step";
    const code = document.createElement("code");
    code.dir = "auto";
    code.textContent = LeanQAYaml.describe(step);
    const remove = document.createElement("button");
    remove.type = "button";
    remove.textContent = "×";
    remove.title = "Remove this step";
    remove.setAttribute("aria-label", `Remove step ${index + 1}`);
    remove.addEventListener("click", () => run({ kind: "remove", index }));
    row.append(code, remove);
    item.append(row);
    return item;
  }));
  list.scrollTop = list.scrollHeight;
  $("count").textContent = rec.steps.length ? `(${rec.steps.length})` : "";
  $("password-note").hidden = !rec.steps.some((step) => step.password);
  if (!yamlEdited) $("yaml").value = LeanQAYaml.toYaml($("name").value, rec.steps);
  $("regenerate").hidden = !yamlEdited;
  if (rec.origin) tabOrigin = rec.origin;
  preselectProject();
}

async function run(message) {
  try {
    const answer = await worker(message);
    if (answer && answer.ok === false && answer.error) showMessage(answer.error, "error");
    if (answer && answer.recording) {
      recording = answer.recording;
      render();
    }
    return answer;
  } catch (error) {
    showMessage(String(error.message || error), "error");
    return null;
  }
}

async function start() {
  const tabId = await targetTabId();
  if (tabId == null) return showMessage("No tab to record.", "error");
  yamlEdited = false;
  showMessage("");
  const answer = await run({ kind: "start", tabId });
  if (answer && answer.ok) showMessage("Recording. Use the page as usual; steps appear here.", "ok");
}

async function checkText() {
  const answer = await run({ kind: "checkText" });
  if (!answer || !answer.ok) return;
  const hint = $("hint");
  hint.hidden = answer.result !== "picking";
  hint.textContent = "Click the text on the page that should be visible (Esc cancels).";
}

// ------------------------------------------------------------------ save to LeanQA

function panelUrl() {
  const raw = $("panel").value.trim() || DEFAULT_PANEL;
  try {
    const url = new URL(raw);
    if (url.protocol !== "http:" && url.protocol !== "https:") throw new Error("bad protocol");
    return url.origin + url.pathname.replace(/\/+$/, "");
  } catch (e) {
    throw new Error("The panel URL is not a valid http address.");
  }
}

function originOf(url) {
  try { return new URL(url).origin; } catch (e) { return ""; }
}

function preselectProject() {
  if (!tabOrigin || !projects.length || $("project").dataset.userPicked) return;
  const match = projects.find((p) => originOf(p.base_url) === tabOrigin);
  if (match) $("project").value = match.id;
}

async function loadProjects() {
  const select = $("project");
  try {
    const base = panelUrl();
    const response = await fetch(base + "/api/projects", { headers: { Accept: "application/json" } });
    if (!response.ok) throw new Error(`LeanQA answered ${response.status}`);
    const data = await response.json();
    projects = Array.isArray(data) ? data : Array.isArray(data.projects) ? data.projects : [];
    select.replaceChildren(...projects.map((p) => {
      const option = document.createElement("option");
      option.value = p.id;
      option.textContent = p.base_url ? `${p.name} (${p.base_url})` : p.name;
      return option;
    }));
    if (!projects.length) showMessage("This LeanQA panel has no projects yet.", "error");
    preselectProject();
  } catch (error) {
    projects = [];
    select.replaceChildren();
    showMessage(`Cannot load projects: ${error.message}. Is the LeanQA panel running?`, "error");
  }
}

async function save() {
  const id = $("project").value;
  if (!id) return showMessage("Choose a project first.", "error");
  const yaml = $("yaml").value;
  $("save").disabled = true;
  showMessage("Saving…");
  try {
    const response = await fetch(`${panelUrl()}/api/projects/${encodeURIComponent(id)}/scenarios`, {
      method: "POST",
      headers: { "Content-Type": "application/json", Accept: "application/json" },
      body: JSON.stringify({ yaml }),
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok) {
      const detail = typeof data.detail === "string" ? data.detail : JSON.stringify(data.detail || data);
      throw new Error(detail || `LeanQA answered ${response.status}`);
    }
    const project = projects.find((p) => p.id === id);
    showMessage(`Saved "${data.name || "scenario"}" to ${project ? project.name : "the project"}.`, "ok");
  } catch (error) {
    showMessage(`Not saved: ${error.message}`, "error");
  } finally {
    $("save").disabled = false;
  }
}

// ------------------------------------------------------------------ wiring

$("start").addEventListener("click", start);
$("stop").addEventListener("click", () => run({ kind: "stop" }));
$("clear").addEventListener("click", () => { yamlEdited = false; run({ kind: "clear" }); });
$("check-text").addEventListener("click", checkText);
$("check-url").addEventListener("click", () => run({ kind: "checkUrl" }));
$("name").addEventListener("input", () => {
  worker({ kind: "rename", name: $("name").value }).catch(() => {});
  if (!yamlEdited && recording) $("yaml").value = LeanQAYaml.toYaml($("name").value, recording.steps);
});
$("yaml").addEventListener("input", () => { yamlEdited = true; $("regenerate").hidden = false; });
$("regenerate").addEventListener("click", () => { yamlEdited = false; render(); });
$("copy").addEventListener("click", async () => {
  try {
    await navigator.clipboard.writeText($("yaml").value);
    showMessage("YAML copied.", "ok");
  } catch (e) {
    $("yaml").select();
    showMessage("Copy failed; the YAML is selected, press Ctrl+C / Cmd+C.", "error");
  }
});
$("panel").addEventListener("change", () => {
  chrome.storage.local.set({ panelUrl: $("panel").value.trim() });
  loadProjects();
});
$("project").addEventListener("change", () => { $("project").dataset.userPicked = "1"; });
$("reload-projects").addEventListener("click", loadProjects);
$("save").addEventListener("click", save);

chrome.storage.onChanged.addListener((changes, area) => {
  if (area === "session" && changes.recording) {
    recording = changes.recording.newValue || null;
    if (recording && recording.steps.some((s) => s.action === "expect_text")) $("hint").hidden = true;
    render();
  }
});

(async function init() {
  const { panelUrl: saved } = await chrome.storage.local.get("panelUrl");
  $("panel").value = saved || DEFAULT_PANEL;
  const answer = await worker({ kind: "get" }).catch(() => null);
  recording = answer ? answer.recording : null;
  if (!recording || !recording.origin) {
    const tabId = await targetTabId();
    const tab = tabId != null ? await chrome.tabs.get(tabId).catch(() => null) : null;
    if (tab && tab.url) tabOrigin = originOf(tab.url);
  }
  render();
  loadProjects();
})();
