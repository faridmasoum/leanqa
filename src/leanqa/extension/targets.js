/*
 * Target selection for the recorder: given a DOM element, pick the most robust LeanQA TARGET.
 * Order: testid, role + accessible name, label, placeholder, short text, css.
 * Matching rules mirror Playwright's defaults closely enough to tell whether a target is unique:
 * case-insensitive substring by default, `exact: true` for a whole-string match, `nth` as a last resort.
 */
(() => {
  "use strict";

  const MAX_NAME = 80;
  const MAX_TEXT = 50;

  const INTERACTIVE = [
    "button", "a[href]", "area[href]", "input", "select", "textarea", "summary", "label",
    "[role=button]", "[role=link]", "[role=menuitem]", "[role=menuitemcheckbox]", "[role=menuitemradio]",
    "[role=tab]", "[role=checkbox]", "[role=radio]", "[role=switch]", "[role=option]", "[role=treeitem]",
  ].join(",");

  const TEXT_INPUT_TYPES = new Set(["", "text", "email", "tel", "url", "search", "password", "number",
    "date", "datetime-local", "month", "week", "time"]);
  const BUTTON_INPUT_TYPES = new Set(["button", "submit", "reset", "image"]);
  const NAME_FROM_CONTENT = new Set(["button", "link", "heading", "checkbox", "radio", "switch", "option", "tab",
    "menuitem", "menuitemcheckbox", "menuitemradio", "treeitem", "cell", "columnheader", "rowheader", "tooltip"]);

  const collapse = (text) => String(text || "").replace(/\s+/g, " ").trim();
  const inputType = (el) => (el.getAttribute("type") || "").toLowerCase();

  function isTextEntry(el) {
    if (el instanceof HTMLTextAreaElement) return true;
    return el instanceof HTMLInputElement && TEXT_INPUT_TYPES.has(inputType(el));
  }

  function isVisible(el) {
    if (!el.isConnected || !el.getClientRects().length) return false;
    const style = getComputedStyle(el);
    return style.visibility !== "hidden" && style.visibility !== "collapse";
  }

  function roleOf(el) {
    const explicit = (el.getAttribute("role") || "").trim().split(/\s+/)[0];
    if (explicit) return explicit.toLowerCase();
    const tag = el.tagName.toLowerCase();
    switch (tag) {
      case "button": return "button";
      case "a": case "area": return el.hasAttribute("href") ? "link" : "";
      case "select": return el.multiple || el.size > 1 ? "listbox" : "combobox";
      case "textarea": return "textbox";
      case "option": return "option";
      case "img": return el.getAttribute("alt") === "" ? "presentation" : "img";
      case "h1": case "h2": case "h3": case "h4": case "h5": case "h6": return "heading";
      case "input": {
        const type = inputType(el);
        if (BUTTON_INPUT_TYPES.has(type)) return "button";
        if (type === "checkbox") return "checkbox";
        if (type === "radio") return "radio";
        if (type === "range") return "slider";
        if (type === "number") return "spinbutton";
        if (type === "search") return el.hasAttribute("list") ? "combobox" : "searchbox";
        if (["", "text", "email", "tel", "url"].includes(type)) return el.hasAttribute("list") ? "combobox" : "textbox";
        return "";
      }
      default: return "";
    }
  }

  /* Text of a subtree as a screen reader would read it: skips hidden parts, uses alt text of images. */
  function contentText(node, depth = 0) {
    if (depth > 30) return "";
    if (node.nodeType === Node.TEXT_NODE) return node.data;
    if (node.nodeType !== Node.ELEMENT_NODE) return "";
    const el = node;
    if (el.getAttribute("aria-hidden") === "true" || el.hidden) return "";
    const tag = el.tagName.toLowerCase();
    if (tag === "script" || tag === "style" || tag === "template" || tag === "noscript") return "";
    if (depth > 0) {
      const style = getComputedStyle(el);
      if (style.display === "none" || style.visibility === "hidden") return "";
      const label = el.getAttribute("aria-label");
      if (label && label.trim()) return " " + label + " ";
    }
    if (tag === "img") return " " + (el.getAttribute("alt") || "") + " ";
    if (tag === "input" && BUTTON_INPUT_TYPES.has(inputType(el))) return " " + (el.value || "") + " ";
    if (tag === "select" || tag === "textarea" || (tag === "input" && depth > 0)) return "";
    let out = "";
    for (const child of el.childNodes) out += contentText(child, depth + 1);
    const display = depth > 0 ? getComputedStyle(el).display : "inline";
    return display === "inline" ? out : " " + out + " ";
  }

  function textOfIds(el, attr) {
    const ids = (el.getAttribute(attr) || "").trim().split(/\s+/).filter(Boolean);
    return collapse(ids.map((id) => {
      const ref = el.ownerDocument.getElementById(id);
      return ref ? contentText(ref, 1) : "";
    }).join(" "));
  }

  /* What get_by_label would match: <label> text, aria-labelledby, aria-label. */
  function labelText(el) {
    const viaIds = textOfIds(el, "aria-labelledby");
    if (viaIds) return viaIds;
    const aria = collapse(el.getAttribute("aria-label"));
    if (aria) return aria;
    if (el.labels && el.labels.length) {
      return collapse(Array.from(el.labels, (label) => contentText(label)).join(" "));
    }
    return "";
  }

  function accessibleName(el) {
    const viaIds = textOfIds(el, "aria-labelledby");
    if (viaIds) return viaIds;
    const aria = collapse(el.getAttribute("aria-label"));
    if (aria) return aria;
    const tag = el.tagName.toLowerCase();
    if (tag === "input" && BUTTON_INPUT_TYPES.has(inputType(el))) {
      const type = inputType(el);
      if (type === "image") return collapse(el.getAttribute("alt") || el.value);
      return collapse(el.value) || (type === "submit" ? "Submit" : type === "reset" ? "Reset" : "");
    }
    if (tag === "input" || tag === "select" || tag === "textarea") {
      const label = labelText(el);
      if (label) return label;
      return collapse(el.getAttribute("title") || el.getAttribute("placeholder"));
    }
    if (tag === "img") return collapse(el.getAttribute("alt") || el.getAttribute("title"));
    if (NAME_FROM_CONTENT.has(roleOf(el))) {
      const text = collapse(contentText(el));
      if (text) return text;
    }
    return collapse(el.getAttribute("title"));
  }

  /* The element a click is really about: the button or link around an icon or span. */
  function interactiveAncestor(el) {
    return el instanceof Element ? el.closest(INTERACTIVE) : null;
  }

  function testidFor(el, clicked) {
    const own = el.getAttribute("data-testid");
    if (own) return { el, id: own };
    if (clicked && clicked !== el) return null;
    let node = clicked || el;
    for (let level = 0; node && level <= 3; level += 1, node = node.parentElement) {
      const id = node.getAttribute && node.getAttribute("data-testid");
      if (id) return { el: node, id };
    }
    return null;
  }

  // ---------------------------------------------------------------- uniqueness

  const matches = (text, wanted, exact) => {
    const a = collapse(text).toLowerCase();
    const b = collapse(wanted).toLowerCase();
    return exact ? a === b : a.includes(b);
  };

  function allElements() {
    return Array.from(document.querySelectorAll("body *"));
  }

  function candidatesFor(kind, value, exact) {
    switch (kind) {
      case "testid":
        return Array.from(document.querySelectorAll(`[data-testid="${CSS.escape(value.testid)}"]`));
      case "role":
        return allElements().filter((el) => roleOf(el) === value.role && matches(accessibleName(el), value.name, exact));
      case "label":
        return Array.from(document.querySelectorAll("input,select,textarea,[aria-label],[aria-labelledby]"))
          .filter((el) => matches(labelText(el), value.label, exact));
      case "placeholder":
        return Array.from(document.querySelectorAll("[placeholder]"))
          .filter((el) => matches(el.getAttribute("placeholder"), value.placeholder, exact));
      case "text":
        // Playwright matches the innermost elements that contain the text.
        return allElements().filter((el) => matches(el.textContent, value.text, exact) &&
          !Array.from(el.children).some((child) => matches(child.textContent, value.text, exact)));
      default:
        return [];
    }
  }

  /* LeanQA uses the first visible match, or match number `nth` when given. */
  function disambiguate(kind, target, el) {
    for (const exact of [false, true]) {
      const found = candidatesFor(kind, target, exact);
      if (!found.includes(el)) continue;
      const firstVisible = found.slice(0, 8).find(isVisible);
      if (firstVisible === el) return exact ? { ...target, exact: true } : target;
      if (exact) return { ...target, exact: true, nth: found.indexOf(el) };
    }
    return null;
  }

  // ---------------------------------------------------------------- css fallback

  function stableId(id) {
    if (!id || !/^[A-Za-z][\w-]*$/.test(id) || id.length > 40) return false;
    if (/\d{4,}/.test(id)) return false;
    if (id.split(/[-_]/).some((part) => part.length >= 6 && /^[0-9a-f]+$/i.test(part) && /\d/.test(part))) return false;
    if (/^(ember|react-|mui-|radix-|headlessui-|rc-|ext-gen|yui_|gwt-|j_id)/i.test(id)) return false;
    return document.querySelectorAll("#" + CSS.escape(id)).length === 1;
  }

  const unique = (selector) => {
    try { return document.querySelectorAll(selector).length === 1; } catch (e) { return false; }
  };

  function cssFor(el) {
    if (stableId(el.id)) return "#" + CSS.escape(el.id);
    const dataTest = el.getAttribute("data-test");
    if (dataTest) {
      const selector = `[data-test="${CSS.escape(dataTest)}"]`;
      if (unique(selector)) return selector;
    }
    const name = el.getAttribute("name");
    if (name && /^(input|select|textarea|button)$/i.test(el.tagName)) {
      const selector = `${el.tagName.toLowerCase()}[name="${CSS.escape(name)}"]`;
      if (unique(selector)) return selector;
    }
    const parts = [];
    for (let node = el; node && node.nodeType === Node.ELEMENT_NODE && node !== document.documentElement;
      node = node.parentElement) {
      if (node !== el && stableId(node.id)) {
        parts.unshift("#" + CSS.escape(node.id));
        break;
      }
      const tag = node.tagName.toLowerCase();
      const parent = node.parentElement;
      const same = parent ? Array.from(parent.children).filter((c) => c.tagName === node.tagName) : [];
      parts.unshift(same.length > 1 ? `${tag}:nth-of-type(${same.indexOf(node) + 1})` : tag);
      const selector = parts.join(" > ");
      if (tag !== "body" && unique(selector)) return selector;
    }
    return parts.join(" > ");
  }

  // ---------------------------------------------------------------- public api

  /**
   * Choose a target for an element.
   * @param {Element} el the element the action is about (already the interactive ancestor if any)
   * @param {{clicked?: Element}} [options] the element under the pointer, for the data-testid search
   * @returns {object} a TARGET mapping
   */
  function targetFor(el, options = {}) {
    const attempts = [];
    const testid = testidFor(el, options.clicked);
    if (testid) attempts.push(() => (testid.el === el ? disambiguate("testid", { testid: testid.id }, el) : { testid: testid.id }));

    const role = roleOf(el);
    const name = accessibleName(el);
    const label = labelText(el);
    const field = isTextEntry(el) || el instanceof HTMLSelectElement;
    const byRole = () => (role && name && name.length <= MAX_NAME && role !== "presentation" && role !== "none"
      ? disambiguate("role", { role, name }, el) : null);
    const byLabel = () => (label && label.length <= MAX_NAME ? disambiguate("label", { label }, el) : null);

    // Form fields read best as {label}; everything else as {role, name}.
    if (field) attempts.push(byLabel, byRole); else attempts.push(byRole, byLabel);

    const placeholder = collapse(el.getAttribute("placeholder"));
    if (placeholder && placeholder.length <= MAX_NAME) attempts.push(() => disambiguate("placeholder", { placeholder }, el));
    if (!field) {
      const text = collapse(contentText(el));
      if (text && text.length <= MAX_TEXT) attempts.push(() => disambiguate("text", { text }, el));
    }
    for (const attempt of attempts) {
      try {
        const target = attempt();
        if (target) return target;
      } catch (e) { /* fall through to the next strategy */ }
    }
    return { css: cssFor(el) };
  }

  /* Visible text for an expect_text check: first non-empty line, at most 80 characters. */
  function visibleText(el) {
    const raw = (el && (el.innerText || el.textContent)) || "";
    const line = raw.split(/\n/).map(collapse).find(Boolean) || "";
    return line.slice(0, MAX_NAME).trim();
  }

  globalThis.LeanQATargets = Object.freeze({
    targetFor, interactiveAncestor, accessibleName, labelText, roleOf, isTextEntry, visibleText, collapse,
  });
})();
