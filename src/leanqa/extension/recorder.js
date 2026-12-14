/*
 * Recorder (page side): turns trusted user actions into LeanQA steps and hands them to the service worker.
 * Listeners are attached only while this tab is being recorded.
 */
(() => {
  "use strict";

  const T = globalThis.LeanQATargets;
  const recorded = new WeakMap(); // field -> last value sent as a fill step
  let active = false;
  let picking = false;
  let lastEnterAt = 0;
  let savedCursor = "";
  let send = () => {};

  const origin = (event) => {
    const path = event.composedPath ? event.composedPath() : [];
    return path[0] instanceof Element ? path[0] : event.target instanceof Element ? event.target : null;
  };
  const onHud = (el) => globalThis.LeanQAHud && globalThis.LeanQAHud.contains(el);

  function emit(step) {
    send({ ...step, at: Date.now() });
  }

  function fillValue(el) {
    return el instanceof HTMLInputElement && el.type === "password" ? "<password>" : el.value;
  }

  function flushFill(el) {
    const value = fillValue(el);
    if (recorded.get(el) === value) return;
    recorded.set(el, value);
    emit({ action: "fill", target: T.targetFor(el), value, password: value === "<password>" });
  }

  // ------------------------------------------------------------------ listeners

  function onClick(event) {
    if (!event.isTrusted || event.button !== 0) return;
    const clicked = origin(event);
    if (!clicked || onHud(clicked)) return;
    if (picking) {
      event.preventDefault();
      event.stopImmediatePropagation();
      finishPick(clicked);
      return;
    }
    // Enter in a form fires a synthetic click on the submit button: the press step already covers it.
    if (event.detail === 0 && Date.now() - lastEnterAt < 1000) return;
    const el = T.interactiveAncestor(clicked) || clicked;
    if (el instanceof HTMLLabelElement) {
      if (el.control) return; // the control's own change event is recorded instead
    } else if (el instanceof HTMLSelectElement || el instanceof HTMLOptionElement || T.isTextEntry(el)) {
      return; // focusing a field is not a step; its value is recorded on change
    } else if (el instanceof HTMLInputElement && ["checkbox", "radio", "file", "range", "color"].includes(el.type)) {
      return;
    }
    emit({ action: "click", target: T.targetFor(el, { clicked }) });
  }

  function onDblClick(event) {
    if (!event.isTrusted || picking) return;
    const clicked = origin(event);
    if (!clicked || onHud(clicked)) return;
    const el = T.interactiveAncestor(clicked) || clicked;
    if (T.isTextEntry(el) || el instanceof HTMLSelectElement) return;
    emit({ action: "dblclick", target: T.targetFor(el, { clicked }) });
  }

  function onChange(event) {
    const el = origin(event);
    if (!el) return;
    // Selecting an option can arrive as an untrusted change event (e.g. from automation); everything else must be trusted.
    if (!event.isTrusted && !(el instanceof HTMLSelectElement)) return;
    if (el instanceof HTMLSelectElement) {
      const option = el.selectedOptions[0];
      if (option) emit({ action: "select", target: T.targetFor(el), value: T.collapse(option.label || option.text) });
    } else if (el instanceof HTMLInputElement && (el.type === "checkbox" || el.type === "radio")) {
      emit({ action: el.checked ? "check" : "uncheck", target: T.targetFor(el) });
    } else if (T.isTextEntry(el)) {
      flushFill(el);
    }
  }

  function onKeyDown(event) {
    if (picking && event.key === "Escape") {
      stopPick();
      return;
    }
    if (!event.isTrusted || event.key !== "Enter" || event.isComposing || event.keyCode === 229 || event.repeat) return;
    if (event.shiftKey || event.ctrlKey || event.altKey || event.metaKey) return;
    const el = origin(event);
    if (!(el instanceof HTMLInputElement) || !T.isTextEntry(el)) return;
    flushFill(el);
    lastEnterAt = Date.now();
    emit({ action: "press", value: "Enter" });
  }

  const LISTENERS = [["click", onClick], ["dblclick", onDblClick], ["change", onChange], ["keydown", onKeyDown]];

  function setActive(on) {
    if (on === active) return;
    active = on;
    for (const [type, handler] of LISTENERS) {
      if (on) window.addEventListener(type, handler, true);
      else window.removeEventListener(type, handler, true);
    }
    if (!on) stopPick();
  }

  // ------------------------------------------------------------------ checks

  function startPick() {
    const selected = T.collapse(String(window.getSelection ? window.getSelection() : "")).slice(0, 80).trim();
    if (selected) {
      emit({ action: "expect_text", value: selected });
      return "added";
    }
    if (!picking) savedCursor = document.documentElement.style.getPropertyValue("cursor");
    picking = true;
    document.documentElement.style.setProperty("cursor", "crosshair");
    return "picking";
  }

  function stopPick() {
    if (!picking) return;
    picking = false;
    if (savedCursor) document.documentElement.style.setProperty("cursor", savedCursor);
    else document.documentElement.style.removeProperty("cursor");
  }

  function finishPick(el) {
    stopPick();
    const text = T.visibleText(el);
    if (text) emit({ action: "expect_text", value: text });
  }

  const currentPath = () => location.pathname + location.search;

  globalThis.LeanQARecorder = Object.freeze({
    init(sender) { send = sender; },
    setActive,
    startPick,
    currentPath,
  });
})();
