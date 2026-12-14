/*
 * Recorded steps -> LeanQA scenario YAML.
 * Every string is written as a JSON-style double-quoted scalar, which YAML reads back verbatim
 * (Unicode, colons, '#', quotes, leading and trailing spaces included).
 */
(() => {
  "use strict";

  const TARGET_KEYS = ["testid", "role", "name", "label", "placeholder", "text", "css", "exact", "nth"];
  const WITH_TARGET = new Set(["click", "dblclick", "check", "uncheck"]);
  const WITH_TARGET_AND_VALUE = new Set(["fill", "select"]);
  const BARE = new Set(["back", "forward", "reload"]);

  /* JSON string escaping plus the characters YAML treats as line breaks or refuses to read. */
  function quote(value) {
    return JSON.stringify(String(value)).replace(/[\u007f-\u009f\u2028\u2029\ufeff\ufffe\uffff]/g,
      (ch) => "\\u" + ch.charCodeAt(0).toString(16).padStart(4, "0"));
  }

  function target(t) {
    const parts = [];
    for (const key of TARGET_KEYS) {
      const value = t[key];
      if (value === undefined || value === null || value === "" || value === false) continue;
      if (key === "exact") parts.push("exact: true");
      else if (key === "nth") parts.push(`nth: ${Math.max(0, Math.floor(Number(value)) || 0)}`);
      else parts.push(`${key}: ${quote(value)}`);
    }
    return `{${parts.join(", ")}}`;
  }

  function step(s) {
    if (BARE.has(s.action)) return s.action;
    if (WITH_TARGET.has(s.action)) return `${s.action}: ${target(s.target || {})}`;
    if (WITH_TARGET_AND_VALUE.has(s.action)) {
      return `${s.action}: {target: ${target(s.target || {})}, value: ${quote(s.value ?? "")}}`;
    }
    return `${s.action}: ${quote(s.value ?? "")}`;
  }

  /**
   * @param {string} name scenario name
   * @param {Array<object>} steps recorded steps ({action, target?, value?})
   * @returns {string} YAML text
   */
  function toYaml(name, steps) {
    const lines = [`name: ${quote(name || "Recorded scenario")}`, steps.length ? "steps:" : "steps: []"];
    for (const s of steps) lines.push(`  - ${step(s)}`);
    return lines.join("\n") + "\n";
  }

  /* One-line description of a step for the popup list. */
  function describe(s) {
    return step(s);
  }

  globalThis.LeanQAYaml = Object.freeze({ toYaml, describe, quote });
})();
