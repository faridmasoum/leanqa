"""JavaScript that runs inside the tested page. Kept in one place so it is easy to review."""

from . import sidefx

# Installed with add_init_script, so it exists in every document before page code runs.
HELPERS = r"""
(() => {
  if (window.__leanqa) return;
  const q = {};
  q.xss = 0;
  // Hosts whose shadow root is closed: nothing outside the page's own code can look in, so a failed lookup there
  // says so instead of "not found". Wrapped before the page's scripts run.
  q.closed = new WeakSet();
  q.closedHosts = [];
  try {
    const attach = Element.prototype.attachShadow;
    Element.prototype.attachShadow = function (init) {
      const root = attach.call(this, init);
      if (init && init.mode === 'closed') { q.closed.add(this); q.closedHosts.push(this); }
      return root;
    };
  } catch (e) {}
  // The open shadow roots in the page (a chat widget, a web component), nested ones included.
  q.roots = () => {
    const out = [];
    const walk = (root) => { for (const el of root.querySelectorAll('*')) if (el.shadowRoot) { out.push(el.shadowRoot); walk(el.shadowRoot); } };
    if (document.documentElement) walk(document);
    return out;
  };
  // querySelectorAll in the page and in every open shadow root.
  q.deepAll = (sel) => {
    const out = Array.from(document.querySelectorAll(sel));
    for (const root of q.roots()) out.push(...root.querySelectorAll(sel));
    return out;
  };
  // The parent of a node, from the top of a shadow tree to its host.
  q.up = (node) => node.parentElement || (node.parentNode && node.parentNode.host) || null;
  q.visible = (el) => {
    if (!el || !el.getBoundingClientRect) return false;
    const r = el.getBoundingClientRect();
    if (r.width < 1 || r.height < 1) return false;
    const s = getComputedStyle(el);
    return s.visibility !== 'hidden' && s.display !== 'none' && parseFloat(s.opacity || '1') > 0.01;
  };
  // Hidden by a parent: inert, hidden from assistive technology, a closed dialog or details, or a parent that is
  // not displayed, invisible or faded out.
  q.hiddenTree = (el) => {
    if (!el || !el.closest) return true;
    if (el.closest('[inert], [aria-hidden=true], [hidden], dialog:not([open]), details:not([open]) > :not(summary)')) return true;
    for (let node = q.up(el); node && node !== document.documentElement; node = q.up(node)) {
      const s = getComputedStyle(node);
      if (s.display === 'none' || s.visibility === 'hidden' || Number(s.opacity) < 0.05) return true;
    }
    return false;
  };
  // Cut out of view by a parent that hides its overflow (a collapsed sidebar, a width-0 panel).
  q.clipped = (el) => {
    if (!el || !el.getBoundingClientRect) return true;
    const r = el.getBoundingClientRect();
    if (r.width < 1 || r.height < 1) return false;  // no box of its own: nothing for a parent to cut off
    let left = r.left, top = r.top, right = r.right, bottom = r.bottom;
    for (let node = el.parentElement; node && node !== document.body && node !== document.documentElement; node = node.parentElement) {
      const s = getComputedStyle(node);
      if (s.overflowX === 'visible' && s.overflowY === 'visible' && s.clipPath === 'none') continue;
      const b = node.getBoundingClientRect();
      if (s.overflowX !== 'visible' || s.clipPath !== 'none') { left = Math.max(left, b.left); right = Math.min(right, b.right); }
      if (s.overflowY !== 'visible' || s.clipPath !== 'none') { top = Math.max(top, b.top); bottom = Math.min(bottom, b.bottom); }
      if (right - left < 1 || bottom - top < 1) return true;
    }
    return false;
  };
  // Really in view as a box: visible, not hidden by a parent, not cut off, and at least ``min`` of the window on
  // screen. A closed drawer moved off-screen or hidden from assistive technology is not an open dialog.
  q.inView = (el, min = 0.01) => {
    if (!q.visible(el) || q.hiddenTree(el) || q.clipped(el)) return false;
    const r = el.getBoundingClientRect(), vw = window.innerWidth, vh = window.innerHeight;
    const w = Math.max(0, Math.min(r.right, vw) - Math.max(r.left, 0)), h = Math.max(0, Math.min(r.bottom, vh) - Math.max(r.top, 0));
    return w * h >= min * vw * vh;
  };
  // Visually hidden on purpose, for screen readers only (a "Skip to content" link): a box of a pixel or two, or
  // a clip that leaves nothing.
  q.srOnly = (el) => {
    if (!el || !el.getBoundingClientRect) return false;
    const s = getComputedStyle(el);
    if (s.position !== 'absolute' && s.position !== 'fixed') return false;
    const r = el.getBoundingClientRect();
    if (r.width <= 2 || r.height <= 2) return true;
    const clip = (s.clip || '').replace(/\s+/g, '');
    if (/^rect\(0(px)?,0(px)?,0(px)?,0(px)?\)$/.test(clip) || /^rect\(1px,1px,1px,1px\)$/.test(clip)) return true;
    return /inset\(50%\)|inset\(100%\)|circle\(0/.test(s.clipPath || '');
  };
  // Really on screen for a sighted user.
  q.rendered = (el) => q.visible(el) && !q.hiddenTree(el) && !q.clipped(el) && !q.srOnly(el);
  // Drawn where a sighted person can read it, for text checks: not faded out, not cut off by a parent that hides
  // its overflow, not parked outside the page, not for screen readers only. Scrolled out of view still counts (a
  // person scrolls), also inside a scrolling area of an app shell that hides its own overflow, and so does an inert
  // or aria-hidden region (the page behind a dialog is still drawn). hiddenBy says why not ('' when shown).
  q.name = (node) => {
    if (!node || node.nodeType !== 1) return '';
    const cls = typeof node.className === 'string' ? node.className.trim().split(/\s+/).filter(Boolean).slice(0, 2) : [];
    return node.tagName.toLowerCase() + (node.id ? '#' + node.id : '') + (cls.length ? '.' + cls.join('.') : '');
  };
  q.hiddenBy = (el) => {
    if (!el || !el.getBoundingClientRect) return 'not an element';
    const closed = el.closest('[hidden], dialog:not([open]), details:not([open]) > :not(summary)');
    if (closed) return 'inside ' + q.name(closed) + ', which is closed or hidden';
    let own = getComputedStyle(el);
    while (own.display === 'contents' && el.parentElement) { el = el.parentElement; own = getComputedStyle(el); }
    if (own.display === 'none') return 'display: none on ' + q.name(el);
    if (own.visibility === 'hidden') return 'visibility: hidden on ' + q.name(el);
    const r = el.getBoundingClientRect();
    if (r.width < 1 || r.height < 1) return q.name(el) + ' has no size (' + Math.round(r.width) + 'x' + Math.round(r.height) + ')';
    const doc = document.documentElement;
    if (r.right + scrollX <= 0 || r.bottom + scrollY <= 0 || r.left + scrollX >= Math.max(doc.scrollWidth, innerWidth))
      return 'placed outside the page (at ' + Math.round(r.left + scrollX) + ', ' + Math.round(r.top + scrollY) + ')';
    let left = r.left, top = r.top, right = r.right, bottom = r.bottom, opacity = 1;
    for (let node = el; node && node.nodeType === 1 && node !== doc; node = q.up(node)) {
      const s = node === el ? own : getComputedStyle(node);
      if (s.display === 'none') return 'display: none on ' + q.name(node);
      opacity *= parseFloat(s.opacity || '1');
      if (opacity < 0.05) return 'faded out (opacity ' + s.opacity + ' on ' + q.name(node) + ')';
      // A shadow host is often a box of no size whose widget is drawn fixed on screen: it hides nothing.
      if (node !== el && node.shadowRoot) continue;
      if (q.srOnly(node)) return 'for screen readers only (' + q.name(node) + ')';
      if (node === el || node === document.body) continue;
      const b = node.getBoundingClientRect();
      // A scrolling area: what is inside can be scrolled into its box, so from here up only its box counts.
      const scrollsY = /auto|scroll/.test(s.overflowY) && node.scrollHeight > node.clientHeight + 1;
      const scrollsX = /auto|scroll/.test(s.overflowX) && node.scrollWidth > node.clientWidth + 1;
      if (scrollsY) { top = b.top; bottom = b.bottom; }
      if (scrollsX) { left = b.left; right = b.right; }
      const cutX = /hidden|clip/.test(s.overflowX), cutY = /hidden|clip/.test(s.overflowY);
      if (!cutX && !cutY) continue;
      if (cutX) { left = Math.max(left, b.left); right = Math.min(right, b.right); }
      if (cutY) { top = Math.max(top, b.top); bottom = Math.min(bottom, b.bottom); }
      if (right - left < 1 || bottom - top < 1)
        return 'cut off by ' + q.name(node) + ' (overflow ' + (cutY ? s.overflowY : s.overflowX) + ', ' + Math.round(b.width)
          + 'x' + Math.round(b.height) + ' at ' + Math.round(b.left) + ', ' + Math.round(b.top) + '; the text is at '
          + Math.round(r.left) + ', ' + Math.round(r.top) + ')';
    }
    return '';
  };
  q.shown = (el) => !q.hiddenBy(el);
  // The wizard step or panel a hidden element sits on, and the control that would show it: an element on a step
  // not opened yet is not a defect, only a step too early. null when it is hidden for another reason.
  q.stepOf = (el) => {
    const STEPWORD = /step|wizard|pane|panel|stage|slide|tab|page|screen/i;
    const closedBox = (n) => { const s = getComputedStyle(n), r = n.getBoundingClientRect();
      return s.display === 'none' || s.visibility === 'hidden' || n.hidden || r.width < 1 || r.height < 1; };
    let step = null;
    for (let n = el.parentElement; n && n !== document.body; n = n.parentElement) {
      if (!closedBox(n)) continue;
      const cls = typeof n.className === 'string' ? n.className : '';
      const looks = n.matches('[role=tabpanel], fieldset, section, [data-step], [aria-labelledby]') || STEPWORD.test(cls) || STEPWORD.test(n.id || '');
      const shownSibling = n.parentElement && Array.from(n.parentElement.children).some((c) => c !== n && c.tagName === n.tagName && !closedBox(c));
      if (looks || shownSibling) step = n;
      if (looks && shownSibling) break;
    }
    if (!step) return null;
    const lab = step.getAttribute('aria-labelledby');
    const titleEl = (lab && document.getElementById(lab.split(/\s+/)[0])) || step.querySelector('legend, h1, h2, h3, h4, [class*=title i]');
    const name = ((step.getAttribute('aria-label') || (titleEl && titleEl.textContent) || '').replace(/\s+/g, ' ').trim()).slice(0, 60);
    const label = (c) => ((c.getAttribute('aria-label') || c.innerText || c.value || '').replace(/\s+/g, ' ').trim()).slice(0, 60);
    let reveal = null;
    if (step.id) {
      const opener = [...document.querySelectorAll(`[aria-controls="${CSS.escape(step.id)}"], a[href="#${CSS.escape(step.id)}"]`)].find(q.shown);
      if (opener) reveal = {role: opener.getAttribute('role') || (opener.tagName === 'A' ? 'link' : 'button'), name: label(opener)};
    }
    if (!reveal) {
      const NEXT = /^\s*(next|continue|proceed|forward|go on|next step)\b/i;
      for (let scope = step.parentElement; scope && !reveal; scope = scope.parentElement) {
        const buttons = [...scope.querySelectorAll('button, [role=button], input[type=button], input[type=submit], a')].filter(q.shown);
        const next = buttons.find((b) => NEXT.test(label(b))) || (name && buttons.find((b) => label(b).toLowerCase() === name.toLowerCase()));
        if (next) reveal = {role: next.tagName === 'A' && !next.getAttribute('role') ? 'link' : 'button', name: label(next)};
        if (scope.tagName === 'FORM' || scope === document.body) break;
      }
    }
    const r = step.getBoundingClientRect();
    return {step: q.name(step), name, size: Math.round(r.width) + 'x' + Math.round(r.height), reveal};
  };
  // What a failed check shows about an element: its box and the styles that decide whether it is seen.
  q.box = (el) => {
    if (!el || !el.getBoundingClientRect) return null;
    const r = el.getBoundingClientRect(), s = getComputedStyle(el);
    return {element: q.name(el), box: {x: Math.round(r.left + scrollX), y: Math.round(r.top + scrollY),
            width: Math.round(r.width), height: Math.round(r.height)}, viewport: {width: innerWidth, height: innerHeight},
            display: s.display, visibility: s.visibility, opacity: s.opacity, hidden_by: q.hiddenBy(el)};
  };
  // The editable box a person is typing a message in (round 24): an element that is contenteditable (true or
  // plaintext-only, itself or by an ancestor) and is, or sits in, a form or has role=textbox. What stands in it is
  // a draft, not page content. Returns that box, else null: a bare editable region (a note, a heading) is content.
  q.composer = (el) => {
    let host = null;
    for (let n = el; n && n.nodeType === 1; n = n.parentElement) {
      const v = n.getAttribute('contenteditable');
      if (v === null) continue;
      const mode = v.toLowerCase();
      if (mode === 'false') return null;
      if (mode === '' || mode === 'true' || mode === 'plaintext-only') { host = n; break; }
    }
    if (!host) return null;
    return host.closest('form') || host.getAttribute('role') === 'textbox' || host.closest('[role=textbox]') ? host : null;
  };
  // The text a person reads in an element: its innerText without the drafts of composer boxes in or around it.
  q.content = (el) => {
    if (q.composer(el)) return '';
    let text = el.innerText || '';
    if (!el.querySelector('[contenteditable]')) return text;
    for (const box of el.querySelectorAll('[contenteditable]')) {
      const draft = q.composer(box) === box ? (box.innerText || '').trim() : '';
      if (draft) text = text.replace(draft, '');
    }
    return text;
  };
  // A control whose content is typed text: a textarea, an input that takes text (not a button, submit, checkbox...)
  // or a composer box. A submit or button input shows its value as its label, so it is not one.
  q.fieldEl = (el) => {
    if (!el || el.nodeType !== 1) return false;
    if (el.tagName === 'TEXTAREA') return true;
    if (el.tagName === 'INPUT') return !/^(submit|button|reset|image|checkbox|radio|file|hidden|range|color)$/i.test(el.type || 'text');
    return !!q.composer(el);
  };
  // The deepest elements whose text contains the needle (whitespace and case are not compared), up to 300; null
  // when the page's text does not contain it at all. Text inside a composer box is a draft and is left out.
  // Open shadow roots are searched too: a widget's text is not in the page's own innerText.
  q.textLeaves = (needle) => {
    const norm = (t) => (t || '').replace(/\s+/g, ' ').toLowerCase();
    needle = norm(needle).trim();
    if (!document.body || !needle) return null;
    const has = (el) => !/^(STYLE|SCRIPT|TEMPLATE|NOSCRIPT)$/.test(el.tagName) && norm(el.innerText).includes(needle);
    const out = [];
    const leaves = (stack) => {
      while (stack.length && out.length < 300) {
        const el = stack.pop();
        const kids = Array.from(el.children).filter(has);
        if (kids.length) { stack.push(...kids.reverse()); continue; }
        out.push(el);
      }
    };
    if (has(document.body)) leaves([document.body]);
    for (const root of q.roots()) leaves(Array.from(root.children).filter(has).reverse());
    const content = out.filter((el) => !q.composer(el));
    return content.length ? content : null;
  };
  // The text a person can read under a root (the page, or one shadow root), up to max characters: text that is
  // hidden, for screen readers only or inside a shadow root of its own is left out.
  q.shownText = (root, max) => {
    const parts = [];
    let size = 0;
    const seen = new Map();
    const ok = (el) => { if (!seen.has(el)) seen.set(el, q.shown(el)); return seen.get(el); };
    const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
    for (let node = walker.nextNode(); node && size < max; node = walker.nextNode()) {
      const text = node.textContent.replace(/\s+/g, ' ').trim();
      const parent = node.parentElement;
      if (!text || !parent || /^(STYLE|SCRIPT|TEMPLATE|NOSCRIPT)$/.test(parent.tagName)) continue;
      if (parent.closest('[data-leanqa-hud]') || !ok(parent)) continue;
      parts.push(text);
      size += text.length + 1;
    }
    return parts.join(' ').slice(0, max);
  };
  q.path = (el) => {
    if (!el || el.nodeType !== 1) return '';
    if (el.id && document.querySelectorAll('#' + CSS.escape(el.id)).length === 1) return '#' + CSS.escape(el.id);
    const parts = [];
    let node = el;
    while (node && node.nodeType === 1 && node !== document.documentElement && parts.length < 6) {
      let part = node.tagName.toLowerCase();
      if (node.id && document.querySelectorAll('#' + CSS.escape(node.id)).length === 1) {
        parts.unshift('#' + CSS.escape(node.id));
        return parts.join(' > ');
      }
      const parent = node.parentElement;
      if (parent) {
        const same = Array.from(parent.children).filter((c) => c.tagName === node.tagName);
        if (same.length > 1) part += ':nth-of-type(' + (same.indexOf(node) + 1) + ')';
      }
      parts.unshift(part);
      node = parent;
    }
    return parts.join(' > ');
  };
  q.text = (el, max) => ((el.innerText || el.textContent || '').replace(/\s+/g, ' ').trim()).slice(0, max || 80);
  q.lcp = 0; q.cls = 0;
  try {
    new PerformanceObserver((l) => { for (const e of l.getEntries()) q.lcp = e.startTime; })
      .observe({ type: 'largest-contentful-paint', buffered: true });
    new PerformanceObserver((l) => { for (const e of l.getEntries()) if (!e.hadRecentInput) q.cls += e.value; })
      .observe({ type: 'layout-shift', buffered: true });
  } catch (e) {}
  // Speed measures read by PERF. null means "the browser does not give it (yet)", never 0.
  q.fcp = null; q.longtasks = null; q.inp = null;
  try {
    new PerformanceObserver((l) => {
      for (const e of l.getEntries()) if (e.name === 'first-contentful-paint') q.fcp = e.startTime;
    }).observe({ type: 'paint', buffered: true });
  } catch (e) {}
  try {
    new PerformanceObserver((l) => {
      for (const e of l.getEntries()) if (q.longtasks.length < 2000) q.longtasks.push({ s: e.startTime, d: e.duration });
    }).observe({ type: 'longtask', buffered: true });
    q.longtasks = [];
  } catch (e) {}
  try {
    // Only entries of a real interaction (click, key press) have an interactionId; the slowest one is kept.
    new PerformanceObserver((l) => {
      for (const e of l.getEntries()) if (e.interactionId > 0 && e.duration > (q.inp || 0)) q.inp = e.duration;
    }).observe({ type: 'event', buffered: true, durationThreshold: 16 });
  } catch (e) {}
  Object.defineProperty(window, '__leanqa', { value: q, enumerable: false, configurable: false });
})();
"""

# Elements a user could plausibly be asked to interact with; used for locator healing.
HEAL_CANDIDATES = r"""
() => {
  const q = window.__leanqa;
  const implicit = { a: 'link', button: 'button', select: 'combobox', textarea: 'textbox', summary: 'button',
    h1: 'heading', h2: 'heading', h3: 'heading', img: 'img', label: 'label' };
  const inputRole = { checkbox: 'checkbox', radio: 'radio', submit: 'button', button: 'button', range: 'slider',
    search: 'searchbox' };
  const sel = 'a,button,input,select,textarea,summary,label,[role],[onclick],[contenteditable],[data-testid],[data-test],[data-cy],[data-qa],[data-test-id],h1,h2,h3,img[alt]';
  const testAttrs = ['data-testid', 'data-test', 'data-cy', 'data-qa', 'data-test-id'];
  const out = [];
  let i = 0;
  for (const el of q.deepAll(sel)) {  // widget controls in open shadow roots too
    if (!q.visible(el) || el.closest('[inert]')) continue;  // nobody can use a control in an inert region
    const tag = el.tagName.toLowerCase();
    if (tag === 'input' && el.type === 'hidden') continue;
    const id = String(i++);
    el.setAttribute('data-leanqa-id', id);
    let label = '';
    if (el.labels && el.labels.length) label = q.text(el.labels[0]);
    out.push({
      id, tag,
      role: el.getAttribute('role') || (tag === 'input' ? (inputRole[el.type] || 'textbox') : implicit[tag]) || '',
      text: tag === 'input' ? (el.value && ['submit', 'button'].includes(el.type) ? el.value : '') : q.text(el),
      aria: el.getAttribute('aria-label') || '',
      label,
      placeholder: el.getAttribute('placeholder') || '',
      name: el.getAttribute('name') || '',
      dom_id: el.id || '',
      testid: (testAttrs.map(a => el.getAttribute(a)).find(Boolean)) || '',
      testid_attr: testAttrs.find(a => el.getAttribute(a)) || '',
      title: el.getAttribute('title') || '',
      alt: el.getAttribute('alt') || '',
      editable: el.isContentEditable || tag === 'textarea' || (tag === 'input' && !['checkbox', 'radio', 'submit',
        'button', 'reset', 'image', 'file', 'range', 'color'].includes(el.type)),
    });
    if (out.length >= 400) break;
  }
  return out;
}
"""

PERF = r"""
() => new Promise((resolve) => {
  const q = window.__leanqa || {};
  const paintEntry = () => {
    const e = performance.getEntriesByName('first-contentful-paint')[0];
    return e ? e.startTime : null;
  };
  const read = () => {
    const nav = performance.getEntriesByType('navigation')[0] || {};
    const res = performance.getEntriesByType('resource');
    let bytes = nav.transferSize || 0;
    const heavy = [];
    for (const r of res) {
      bytes += r.transferSize || 0;
      if ((r.transferSize || 0) > 300 * 1024) heavy.push({ url: r.name, kb: Math.round(r.transferSize / 1024) });
    }
    heavy.sort((a, b) => b.kb - a.kb);
    const fcp = q.fcp != null ? q.fcp : paintEntry();
    // Total blocking time: what long tasks kept the page from answering after the first paint (all of them when
    // the first paint is unknown).
    let tasks = null, taskMax = null, tbt = null;
    if (Array.isArray(q.longtasks)) {
      tasks = q.longtasks.length; taskMax = 0; tbt = 0;
      for (const t of q.longtasks) {
        taskMax = Math.max(taskMax, t.d);
        if (fcp === null || t.s >= fcp) tbt += Math.max(t.d - 50, 0);
      }
    }
    const heap = performance.memory && performance.memory.usedJSHeapSize;
    resolve({
      ttfb: Math.round(nav.responseStart || 0),
      dom_content_loaded: Math.round(nav.domContentLoadedEventEnd || 0),
      load: Math.round(nav.loadEventEnd || 0),
      lcp: Math.round(q.lcp || 0),
      cls: Math.round((q.cls || 0) * 1000) / 1000,
      fcp: fcp === null ? null : Math.round(fcp),
      long_tasks: tasks,
      long_task_max: taskMax === null ? null : Math.round(taskMax),
      tbt: tbt === null ? null : Math.round(tbt),
      inp: q.inp ? Math.round(q.inp) : null,  // null: nothing was clicked or typed, which is not "fast"
      js_heap_mb: heap ? Math.round(heap / 104857.6) / 10 : null,
      requests: res.length + 1,
      transfer_kb: Math.round(bytes / 1024),
      dom_nodes: document.getElementsByTagName('*').length,
      heavy: heavy.slice(0, 5),
    });
  };
  setTimeout(() => {
    // A page that paints late (or never) has no first paint yet: wait a little for it, never for good.
    const until = performance.now() + 3000;
    const wait = () => {
      if (q.fcp != null || paintEntry() !== null || performance.now() > until) read();
      else setTimeout(wait, 100);
    };
    wait();
  }, 250);
})
"""

LAYOUT = r"""
() => {
  const q = window.__leanqa;
  const vw = document.documentElement.clientWidth;
  const doc = document.documentElement;
  const overflow = Math.max(doc.scrollWidth, document.body ? document.body.scrollWidth : 0) - vw;
  const offenders = [];
  if (overflow > 2) {
    for (const el of document.body.querySelectorAll('*')) {
      if (!q.visible(el) || el.closest('[data-leanqa-hud]')) continue;
      const r = el.getBoundingClientRect();
      const over = Math.max(r.right - vw, -r.left);
      if (over > 2 && r.width <= vw * 3) {
        const pos = getComputedStyle(el).position;
        if (pos === 'fixed') continue;
        offenders.push({ selector: q.path(el), over: Math.round(over), width: Math.round(r.width) });
      }
    }
    offenders.sort((a, b) => b.over - a.over);
  }
  const small = [];
  if (vw <= 480) {
    for (const el of document.querySelectorAll('a,button,input[type=checkbox],input[type=radio],[role=button]')) {
      if (!q.visible(el)) continue;
      const r = el.getBoundingClientRect();
      if (r.width < 24 || r.height < 24) {
        if (el.tagName === 'A' && getComputedStyle(el).display === 'inline') continue;  // links inside text
        small.push({ selector: q.path(el), size: Math.round(r.width) + 'x' + Math.round(r.height), text: q.text(el, 40) });
      }
    }
  }
  return { viewport: vw, overflow: Math.round(overflow), offenders: offenders.slice(0, 5), small: small.slice(0, 8),
    small_count: small.length };
}
"""

IMAGES = r"""
() => {
  const q = window.__leanqa;
  const out = [];
  // What each file weighed on the wire, by address (the browser's own resource timing: no request of ours). An
  // answer from another site without Timing-Allow-Origin reports 0, which means "not known", never "empty".
  const weight = new Map();
  for (const e of performance.getEntriesByType('resource')) {
    const size = e.encodedBodySize || e.transferSize || 0;
    if (size > 0) weight.set(e.name, Math.max(size, weight.get(e.name) || 0));
  }
  // Authored (not computed) sizes: a box that is fixed in the stylesheet or inline holds its place before the
  // picture arrives; computed styles cannot tell that from a box the picture itself made.
  const SIZED = /^[\d.]+(px|rem|em|vh|vw|vmin|vmax|ch|pt)$/;
  const rules = [];
  const collect = (list, depth) => {
    for (const rule of list) {
      if (rule.cssRules && depth < 3) collect(rule.cssRules, depth + 1);
      if (!rule.style || !rule.selectorText) continue;
      const s = rule.style;
      const h = s.getPropertyValue('height') || s.getPropertyValue('min-height');
      const ratio = s.getPropertyValue('aspect-ratio');
      const pad = s.getPropertyValue('padding-bottom') || s.getPropertyValue('padding-top');
      if (SIZED.test(h) || (ratio && ratio !== 'auto') || /%$/.test(pad)) rules.push(rule.selectorText);
      if (rules.length > 2000) return;
    }
  };
  for (const sheet of document.styleSheets) {
    try { collect(sheet.cssRules, 0); } catch (e) { /* a sheet from another site cannot be read */ }
  }
  const fixed = (el) => {
    const s = el.style;
    if (!s) return false;
    const h = s.getPropertyValue('height') || s.getPropertyValue('min-height');
    const ratio = s.getPropertyValue('aspect-ratio');
    const pad = s.getPropertyValue('padding-bottom') || s.getPropertyValue('padding-top');
    if (SIZED.test(h) || (ratio && ratio !== 'auto') || /%$/.test(pad)) return true;
    return rules.some((sel) => { try { return el.matches(sel); } catch (e) { return false; } });
  };
  const reserved = (img) => {
    if (img.getAttribute('width') && img.getAttribute('height')) return true;
    let node = img;
    for (let up = 0; node && node.nodeType === 1 && up < 4; up++, node = node.parentElement) {
      if (fixed(node)) return true;
    }
    return false;
  };
  for (const img of document.images) {
    // An empty src attribute resolves to the page's own address: nothing was asked for, so nothing is broken.
    const attr = (img.getAttribute('src') || '').trim();
    const srcset = (img.getAttribute('srcset') || '').trim();
    if (!attr && !srcset) continue;
    const src = img.currentSrc || img.src || '';
    if (!src) continue;
    const r = img.getBoundingClientRect();
    const shown = q.visible(img);
    const item = { src, selector: q.path(img), alt: img.getAttribute('alt'), w: Math.round(r.width), h: Math.round(r.height),
      nw: img.naturalWidth, nh: img.naturalHeight, complete: img.complete, visible: shown,
      hidden: q.hiddenTree(img) || (getComputedStyle(img).display === 'none') || q.clipped(img),
      fit: getComputedStyle(img).objectFit, svg: /\.svg(\?|$)/i.test(src) || src.startsWith('data:image/svg'),
      bytes: weight.get(src) || null, dpr: window.devicePixelRatio || 1,
      top: Math.round(r.top + window.scrollY), vh: window.innerHeight,
      loading: (img.getAttribute('loading') || '').toLowerCase(), reserved: reserved(img),
      in_picture: !!img.closest('picture') };
    out.push(item);
    if (out.length >= 150) break;
  }
  return out;
}
"""

IMAGE_LCP = r"""
() => new Promise((resolve) => {
  // The element the browser chose as the largest paint, when it is a picture: the buffered entry arrives at once.
  let last = null;
  const done = () => {
    const el = last && last.element;
    resolve(el && el.tagName === 'IMG' ? (window.__leanqa ? window.__leanqa.path(el) : '') : '');
  };
  try {
    const watch = new PerformanceObserver((list) => { for (const e of list.getEntries()) last = e; });
    watch.observe({ type: 'largest-contentful-paint', buffered: true });
    setTimeout(() => { watch.disconnect(); done(); }, 120);
  } catch (e) { resolve(''); }
})
"""

IMAGE_TEXT = r"""
() => {
  const q = window.__leanqa;
  const out = [];
  const MIN_W = 120, MIN_H = 40;
  const quiet = (el) => {
    // Hidden from a screen reader on purpose: not this check's business.
    for (let node = el; node && node.nodeType === 1; node = node.parentElement) {
      if (node.getAttribute('aria-hidden') === 'true') return true;
    }
    const role = (el.getAttribute('role') || '').toLowerCase();
    return role === 'presentation' || role === 'none';
  };
  const named = (el) => ['aria-label', 'aria-labelledby', 'title'].some((a) => (el.getAttribute(a) || '').trim());
  const control = (el) => el.closest('a[href],button,[role=button],[role=link],[onclick]');
  const check = (el, src, kind) => {
    if (quiet(el) || named(el) || !q.visible(el) || q.hiddenTree(el) || q.clipped(el)) return;
    const r = el.getBoundingClientRect();
    if (r.width < MIN_W || r.height < MIN_H) return;
    if (kind === 'img') {
      if ((el.getAttribute('alt') || '').trim()) return;
      const fig = el.closest('figure');
      if (fig && fig.querySelector('figcaption') && (fig.querySelector('figcaption').textContent || '').trim()) return;
    }
    const link = control(el);
    if (link && (named(link) || (link.innerText || '').trim() || (link !== el && link.querySelector('[aria-label]')))) {
      return;  // the control has a name of its own: what the picture says is not what a screen reader needs
    }
    out.push({ kind, src, selector: q.path(el), w: Math.round(r.width), h: Math.round(r.height),
      control: link ? (link.tagName === 'A' ? 'link' : 'button') : '', alt: el.getAttribute('alt') });
  };
  for (const img of document.images) {
    const src = img.currentSrc || img.src || '';
    if (src && !/^data:image\/svg/.test(src)) check(img, src, 'img');
    if (out.length >= 60) return out;
  }
  let seen = 0;
  for (const el of document.body.querySelectorAll('*')) {
    if (++seen > 4000 || out.length >= 60) break;
    if (/^(IMG|SCRIPT|STYLE|SVG|VIDEO|CANVAS|IFRAME|PICTURE|SOURCE)$/i.test(el.tagName)) continue;
    const bg = getComputedStyle(el).backgroundImage;
    const m = bg && bg.match(/url\(["']?([^"')]+)["']?\)/);
    if (!m) continue;
    if ((el.innerText || el.textContent || '').trim() || el.querySelector('img,svg,canvas,video')) continue;
    const role = (el.getAttribute('role') || '').toLowerCase();
    if (role === 'img' && named(el)) continue;
    let src = m[1];
    try { src = new URL(src, location.href).href; } catch (e) { continue; }
    if (/^data:image\/svg/.test(src)) continue;
    check(el, src, 'background');
  }
  return out;
}
"""

LINKS = r"""
() => {
  const out = new Set();
  for (const a of document.querySelectorAll('a[href]')) {
    const raw = a.getAttribute('href') || '';
    if (!raw || raw.startsWith('#') || /^(mailto|tel|javascript|data|blob|sms):/i.test(raw)) continue;
    if (a.hasAttribute('download')) continue;
    try { out.add(new URL(raw, location.href).href); } catch (e) {}
  }
  return Array.from(out).slice(0, 500);
}
"""

# Links whose href value holds "&amp;" (escaped twice in the HTML), and same-site download links. Marked so an
# issue can point at the element.
LINK_DETAILS = r"""
() => {
  const escaped = [], downloads = [];
  let n = 0;
  for (const a of document.querySelectorAll('a[href]')) {
    const raw = a.getAttribute('href') || '';
    let url = '';
    try { url = new URL(raw, location.href).href; } catch (e) { continue; }
    if (/&amp;/i.test(raw) && escaped.length < 50) {
      a.setAttribute('data-leanqa-esc', String(n));
      escaped.push({ url, raw, selector: `[data-leanqa-esc="${n++}"]`, text: (a.innerText || '').trim().slice(0, 60) });
    } else if (a.hasAttribute('download') && new URL(url).origin === location.origin && downloads.length < 20) {
      downloads.push(url);
    }
  }
  return { escaped, downloads };
}
"""

SEO = r"""
() => {
  const meta = (n) => (document.querySelector('meta[name="' + n + '"]') || {}).content || '';
  return {
    title: document.title || '',
    description: meta('description'),
    viewport: meta('viewport'),
    h1: document.querySelectorAll('h1').length,
    lang: document.documentElement.getAttribute('lang') || '',
    robots: meta('robots'),
  };
}
"""

I18N = r"""
() => {
  const text = (document.body ? document.body.innerText : '') || '';
  const sample = text.slice(0, 20000);
  let rtl = 0, ltr = 0;
  for (const ch of sample) {
    const c = ch.codePointAt(0);
    if ((c >= 0x0590 && c <= 0x08FF) || (c >= 0xFB1D && c <= 0xFEFC)) rtl++;
    else if ((c >= 0x41 && c <= 0x5A) || (c >= 0x61 && c <= 0x7A) || (c >= 0xC0 && c <= 0x24F)) ltr++;
  }
  const grab = (re) => { const m = sample.match(re); return m ? Array.from(new Set(m)).slice(0, 5) : []; };
  return {
    lang: document.documentElement.getAttribute('lang') || '',
    dir: getComputedStyle(document.body || document.documentElement).direction,
    rtl, ltr,
    mojibake: grab(/(?:Ã[\u0080-¿¡-¿]|â€[\u0099\u009c\u009d™œ¦“”]|Â[  -¿]|�)[^\s]{0,12}/g),
    placeholders: grab(/\{\{\s*[\w.$\[\]'" -]{1,40}\s*\}\}|\$\{[\w.]{1,40}\}|%\([a-z_]+\)s|\[object Object\]/g),
    literals: grab(/(?:^|[\s:>])(undefined|NaN)(?=$|[\s<.,!])/gm).map((s) => s.trim()),
  };
}
"""

SECURITY_DOM = r"""
() => ({
  password_fields: document.querySelectorAll('input[type=password]').length,
  mixed: location.protocol === 'https:'
    ? Array.from(document.querySelectorAll('img[src^="http:"],script[src^="http:"],link[href^="http:"],iframe[src^="http:"]'))
        .map((e) => e.src || e.href).slice(0, 5)
    : [],
})
"""

# What kind of field an element is beyond its tag: a combobox that suggests as you type, a <datalist>, or a <select>
# that a library (select2/selectWoo, Choices, Tom Select, Chosen, ...) hides and draws itself. Shared by FORMS and
# FIELD_WIDGET; expects ``q`` (window.__leanqa) in scope. ``opener`` is what a person clicks to open a drawn select.
WIDGET_OF = r"""
const widgetOf = (el) => {
  const tag = el.tagName.toLowerCase();
  const a = (n) => (el.getAttribute(n) || '').toLowerCase();
  const cls = (n) => (n && typeof n.className === 'string') ? n.className : '';
  if (tag === 'select') {
    const next = el.nextElementSibling;
    const drawn = (kind, box, click) => ({ kind, opener: q.path(click || box), popup: '' });
    if (next && /(^|\s)select2(-container)?(\s|$)/.test(cls(next))) return drawn('select2', next, next.querySelector('.select2-selection'));
    if (next && /\bchosen-container\b/.test(cls(next))) return drawn('chosen', next, next.querySelector('.chosen-single, .chosen-choices'));
    if (next && /\bts-wrapper\b/.test(cls(next))) return drawn('tom-select', next, next.querySelector('.ts-control'));
    if (next && /\bnice-select\b/.test(cls(next))) return drawn('nice-select', next);
    const choices = el.closest('.choices');
    if (choices) return drawn('choices', choices, choices.querySelector('.choices__inner'));
    const bs = el.closest('.bootstrap-select');
    if (bs) return drawn('bootstrap-select', bs, bs.querySelector('.dropdown-toggle'));
    return null;
  }
  if (tag !== 'input') return null;
  if (el.list || a('list')) return { kind: 'datalist', opener: '', popup: a('list') };
  const popupOf = (n) => n.getAttribute('aria-controls') || n.getAttribute('aria-owns') || '';
  if (a('role') === 'combobox' || ['list', 'both'].includes(a('aria-autocomplete')) || a('aria-haspopup') === 'listbox')
    return { kind: 'combobox', opener: '', popup: popupOf(el) };
  const wrap = el.closest('[role=combobox]');
  if (wrap) return { kind: 'combobox', opener: '', popup: popupOf(wrap) };
  const c = cls(el) + ' ' + cls(el.parentElement) + ' ' + (el.id || '');
  if (/select2-search__field|choices__input|ui-autocomplete-input|tt-input|awesomplete|MuiAutocomplete|pac-target-input|typeahead|autocomplete|autosuggest|react-select|ts-control|easy-autocomplete/i.test(c))
    return { kind: 'suggest', opener: '', popup: '' };
  return null;
};
"""

FORMS = r"""
(opts) => {
  const q = window.__leanqa;
  /*WIDGET_OF*/
  opts = opts || {};
  const scope = opts.root ? document.querySelector(opts.root) : document;
  if (!scope) return [];
  const body = document.body;
  const danger = /delete|remove|destroy|pay\b|purchase|checkout|place order|unsubscribe|deactivate|cancel account|send (code|sms|otp)|get code|resend|supprimer|eliminar|löschen/i;
  const submitWord = /submit|send|save|ok\b|apply|add|create|update|confirm|continue|next|search|register|sign ?up/i;
  const skipWord = /cancel|close|back|dismiss|reset|clear/i;
  const field = (el) => {
    const tag = el.tagName.toLowerCase();
    if (!['input', 'textarea', 'select'].includes(tag)) return null;
    const type = (el.getAttribute('type') || (tag === 'input' ? 'text' : tag)).toLowerCase();
    if (['hidden', 'submit', 'button', 'reset', 'image', 'file'].includes(type)) return null;
    const widget = widgetOf(el);
    // A <select> a library hides is still a field: it is filled through what the library draws.
    if (el.disabled || el.readOnly || (!q.visible(el) && !(widget && widget.opener))) return null;
    const label = el.labels && el.labels.length ? q.text(el.labels[0], 60) : (el.getAttribute('aria-label') || '');
    const num = (name) => { const v = el.getAttribute(name); return v === null || v === '' ? null : v; };
    return { selector: q.path(el), tag, type, name: el.getAttribute('name') || '',
      required: !!el.required || el.getAttribute('aria-required') === 'true',
      label, placeholder: el.getAttribute('placeholder') || '', options: tag === 'select' ? el.options.length : 0,
      min: num('min'), max: num('max'), minlength: num('minlength'), maxlength: num('maxlength'),
      pattern: num('pattern'), step: num('step'), inputmode: el.getAttribute('inputmode') || '',
      autocomplete: el.getAttribute('autocomplete') || '',
      widget: widget ? widget.kind : '', opener: widget ? widget.opener : '', popup: widget ? widget.popup : '' };
  };
  // Only the fields of one box already found (filling can add fields or options: country, then state).
  if (opts.fieldsOf) {
    const box = document.querySelector(opts.fieldsOf);
    if (!box) return [];
    const els = box.tagName === 'FORM' ? Array.from(box.elements)
      : Array.from(box.querySelectorAll('input, textarea, select')).filter((e) => !e.closest('form'));
    return [{ fields: els.map(field).filter(Boolean) }];
  }
  const buttonsIn = (box) => Array.from(box.querySelectorAll('button, [role=button], input[type=submit], input[type=button]'))
    .filter((b) => q.visible(b) && !b.closest('[data-leanqa-hud]'));
  const pickSubmit = (box, isForm) => {
    if (isForm) {
      const s = box.querySelector('button[type=submit],input[type=submit],button:not([type])');
      if (s) return s;
    }
    const ranked = buttonsIn(box).map((b) => {
      const t = (q.text(b, 40) || b.value || b.getAttribute('aria-label') || '').trim();
      let score = 0;
      if (submitWord.test(t)) score += 4;
      if (skipWord.test(t)) score -= 6;
      if (b.type === 'submit') score += 3;
      return { b, score };
    }).filter((x) => x.score > 0).sort((a, b) => b.score - a.score);
    return ranked.length ? ranked[0].b : null;
  };
  // Real forms, then inputs outside any form grouped by the nearest box that also holds a button.
  const boxes = [];
  const forms = scope.tagName === 'FORM' ? [scope] : Array.from(scope.querySelectorAll('form'));
  for (const f of forms) boxes.push([f, true]);
  const limit = scope === document ? body : scope;
  const loose = new Map();
  for (const el of (scope === document ? document : scope).querySelectorAll('input, textarea, select')) {
    if (el.closest('form') || !field(el)) continue;
    let box = el.parentElement;
    while (box && box !== limit && !buttonsIn(box).length) box = box.parentElement;
    box = box || limit;
    if (!loose.has(box)) loose.set(box, true);
  }
  for (const box of loose.keys()) if (!boxes.some(([b]) => b.contains(box) || box.contains(b))) boxes.push([box, false]);
  const out = [];
  let i = 0;
  for (const [box, isForm] of boxes) {
    const els = isForm ? Array.from(box.elements) : Array.from(box.querySelectorAll('input, textarea, select')).filter((e) => !e.closest('form'));
    const fields = els.map(field).filter(Boolean);
    if (!fields.length) continue;
    const submit = pickSubmit(box, isForm);
    const submitText = submit ? (q.text(submit, 40) || submit.value || submit.getAttribute('aria-label') || '') : '';
    box.setAttribute('data-leanqa-form', String(i));
    out.push({ index: i++, selector: '[data-leanqa-form="' + (i - 1) + '"]', path: q.path(box), real: isForm,
      action: isForm ? (box.getAttribute('action') || '') : '', method: isForm ? (box.getAttribute('method') || 'get').toLowerCase() : 'js',
      fields, submit: submit ? q.path(submit) : '', submit_text: submitText,
      search: box.getAttribute('role') === 'search' || fields.every((f) => f.type === 'search'),
      danger: danger.test(submitText) || danger.test(isForm ? (box.getAttribute('action') || '') : ''),
      novalidate: isForm ? box.noValidate : true,
      heading: ((box.querySelector('legend, h1, h2, h3') || (box.closest('section, article, [role=dialog], main') || document.body).querySelector('h1, h2, h3, legend') || {}).textContent || '').trim().slice(0, 80) });
  }
  return out;
}
""".replace("/*WIDGET_OF*/", WIDGET_OF)

# Everything a sign-in screen is made of, with or without a <form> element (single-page apps often have none).
LOGIN_PROBE = r"""
() => {
  const q = window.__leanqa;
  const words = (el) => [el.getAttribute('name'), el.id, el.getAttribute('placeholder'), el.getAttribute('aria-label'),
    el.getAttribute('autocomplete'), el.labels && el.labels.length ? q.text(el.labels[0], 60) : ''].join(' ').toLowerCase();
  const otpWord = /otp|one[-_ ]?time|verif|\bcode\b|\bpin\b|token/i;
  // Codes that are data, not a sign-in step: a postal code, a national id, a discount.
  const notOtp = /postal|zip|post ?code|country|area|national|discount/i;
  const extraWord = /invit|referr|promo|coupon|voucher/i;
  // Inputs are often transparent overlays on top of custom boxes (one-time codes): opacity does not hide them.
  const shown = (el) => {
    const r = el.getBoundingClientRect();
    if (r.width < 1 || r.height < 1) return false;
    const s = getComputedStyle(el);
    return s.visibility !== 'hidden' && s.display !== 'none';
  };
  const idWord = /user|e-?mail|login|phone|mobile|\btel\b|cell|msisdn|account/i;
  const fields = [];
  let other = 0;
  for (const el of document.querySelectorAll('input, textarea')) {
    const type = (el.getAttribute('type') || 'text').toLowerCase();
    if (['hidden', 'submit', 'button', 'reset', 'image', 'file', 'checkbox', 'radio', 'range', 'color'].includes(type)) continue;
    if (el.disabled || el.readOnly || !shown(el)) continue;
    const hint = words(el);
    const auto = (el.getAttribute('autocomplete') || '').toLowerCase();
    const max = parseInt(el.getAttribute('maxlength') || '0', 10);
    let kind = '';
    if (type === 'password' && !/new-password/.test(auto)) kind = 'password';
    else if (extraWord.test(hint)) kind = 'extra';
    else if (auto === 'one-time-code' || (max > 0 && max <= 1 && /numeric|tel|number|text/.test((el.getAttribute('inputmode') || type))) || (otpWord.test(hint) && !idWord.test(hint) && !notOtp.test(hint))
        || (/code/i.test(hint) && !notOtp.test(hint) && !idWord.test(hint) && max >= 4 && max <= 8
            && /numeric|tel|number/.test(el.getAttribute('inputmode') || type))) kind = 'otp';
    else if (['email', 'tel'].includes(type) || /username|email|tel/.test(auto) || idWord.test(hint)) kind = 'identifier';
    else if (type === 'search' || el.tagName === 'TEXTAREA') { other++; continue; }
    else if (/name|first|last|address|city/.test(hint)) { other++; continue; }
    if (!kind) { other++; continue; }
    if (type === 'password' && /new-password/.test(auto)) { other++; continue; }
    const r = el.getBoundingClientRect();
    fields.push({ kind, selector: q.path(el), type, maxlength: max, label: hint.replace(/\s+/g, ' ').trim().slice(0, 80),
      top: Math.round(r.top) });
  }
  const pwd = fields.filter((f) => f.kind === 'password').length;
  if (pwd > 1) {  // a sign-up form asks for the password twice: not a sign-in
    return { fields: [], other: other + fields.length, submit: null, heading: '', error: '', signup: true };
  }
  const submitWord = /log ?in|sign ?in|continue|next|submit|send|verify|confirm|get code|enter/i;
  const skipWord = /google|apple|facebook|github|microsoft|twitter|forgot|register|sign ?up|create account|resend|send again|again|back|cancel|change/i;
  let submit = null;
  const scope = fields.length ? (document.querySelector(fields[0].selector) || {}).closest?.('form, [role=dialog], main, section, div') : null;
  const buttons = Array.from(document.querySelectorAll('button, input[type=submit], input[type=button], [role=button], a[role=button]'))
    .filter((b) => q.visible(b));
  const label = (b) => (q.text(b, 40) || b.value || b.getAttribute('aria-label') || '').trim();
  const ranked = buttons.map((b) => {
    const text = label(b);
    let score = 0;
    if (b.type === 'submit' || (b.tagName === 'BUTTON' && !b.getAttribute('type') && b.closest('form'))) score += 3;
    if (submitWord.test(text)) score += 4;
    if (skipWord.test(text)) score -= 6;
    if (scope && scope.contains(b)) score += 2;
    return { b, text, score };
  }).filter((x) => x.score > 0).sort((a, b) => b.score - a.score);
  if (ranked.length) submit = { selector: q.path(ranked[0].b), text: ranked[0].text, disabled: !!ranked[0].b.disabled };
  const heading = Array.from(document.querySelectorAll('h1,h2,h3,legend,[role=heading]')).filter(q.visible)
    .map((h) => q.text(h, 60)).join(' | ').slice(0, 200);
  let error = '';
  for (const el of document.querySelectorAll('[role=alert],[aria-live=assertive],.error,.alert-danger,.invalid-feedback,.text-danger,.toast,[class*="error" i]')) {
    if (q.visible(el) && q.text(el, 5)) { error = q.text(el, 120); break; }
  }
  return { fields, other, submit, heading, error, title: document.title || '', signup: false };
}
"""

# Error and validation messages showing now (alerts, field errors, toasts, red bubbles), short ones only, newest
# last: a failed check quotes them, since they often say why ("the kitchen does not operate on Saturdays").
VISIBLE_ERRORS = r"""
() => {
  const q = window.__leanqa;
  const sel = '[role=alert],[aria-live=assertive],.error,.errors,.alert-danger,.alert-error,.invalid-feedback,' +
    '.text-danger,.text-red-500,.text-red-600,.toast-error,[class*="error" i],[class*="invalid" i],' +
    '[class*="danger" i],[data-error],[aria-invalid=true]';
  const out = [];
  const add = (text) => {
    text = (text || '').replace(/\s+/g, ' ').trim();
    if (text.length >= 3 && text.length <= 200 && !out.includes(text) && !out.some((t) => t.includes(text)))
      out.push(text);
  };
  for (const el of q.deepAll(sel)) {
    if (el.closest('[data-leanqa-hud]') || !q.visible(el)) continue;
    if (el.matches('input,select,textarea,[aria-invalid=true]')) {
      for (const id of (el.getAttribute('aria-errormessage') || el.getAttribute('aria-describedby') || '').split(/\s+/)) {
        const msg = id && document.getElementById(id);
        if (msg && q.visible(msg)) add(msg.innerText);
      }
      continue;
    }
    if (el.querySelector('form, main, nav, input, select, textarea')) continue;  // a container, not the message
    add(el.innerText);
  }
  return out.slice(-3);
}
"""

# Dialogs, sheets and banners that sit on top of the page (install prompts, cookie banners, promotions, ...).
OVERLAY_PROBE = r"""
() => {
  const q = window.__leanqa;
  const vw = window.innerWidth, vh = window.innerHeight;
  const seen = new Set();
  const out = [];
  const area = (r) => Math.max(0, Math.min(r.right, vw) - Math.max(r.left, 0)) * Math.max(0, Math.min(r.bottom, vh) - Math.max(r.top, 0));
  const consider = (el, how) => {
    if (!el || seen.has(el) || !q.inView(el)) return;
    for (const s of seen) if (s.contains(el)) return;
    const r = el.getBoundingClientRect();
    const share = area(r) / (vw * vh);
    const text = q.text(el, 400);
    if (!text && !el.querySelector('button, [role=button], a, input')) return;
    seen.add(el);
    const buttons = Array.from(el.querySelectorAll('button, [role=button], a[href], input[type=button], input[type=submit], [aria-label*=close i], [class*=close i]'))
      .filter(q.visible).slice(0, 12)
      .map((b) => ({ text: (q.text(b, 40) || b.value || '').trim(), aria: (b.getAttribute('aria-label') || b.getAttribute('title') || '').slice(0, 40),
                     cls: (typeof b.className === 'string' ? b.className : '').slice(0, 60), selector: q.path(b),
                     icon: !(b.innerText || '').trim() && !!b.querySelector('svg[class*="lucide-x" i], svg[class*="close" i], svg[class*="times" i], svg[class*="xmark" i], [class*="icon-x" i]') }));
    const inputs = Array.from(el.querySelectorAll('input:not([type=hidden]), textarea, select')).filter(q.visible).length;
    out.push({ selector: q.path(el), how, text, buttons, inputs, share: Math.round(share * 100) / 100,
               bottom: r.bottom >= vh - 2, top: r.top <= 2 });
  };
  for (const el of document.querySelectorAll('dialog[open], [role=dialog], [role=alertdialog], [aria-modal=true]')) consider(el, 'dialog');
  // Fixed boxes on top of the content: modals without roles, bottom sheets, banners.
  const fixed = [];
  const all = document.body ? document.body.querySelectorAll('*') : [];
  for (let i = 0; i < all.length && i < 6000 && fixed.length < 40; i++) {
    const el = all[i];
    const s = getComputedStyle(el);
    if (s.position !== 'fixed') continue;  // sticky headers are part of the page
    const z = parseInt(s.zIndex || '0', 10) || 0;
    if (z < 10) continue;
    fixed.push(el);
  }
  for (const el of fixed) {
    const r = el.getBoundingClientRect();
    const share = area(r) / (vw * vh);
    const isNav = el.matches('header, nav, footer, [role=navigation], [role=banner], [role=tablist]')
      || !!el.querySelector('nav, [role=navigation], [role=tablist]');
    if (isNav) continue;
    // An app's tab bar or toolbar pinned to the top or bottom: a row of short labels, no fields, no message.
    const controls = el.querySelectorAll('a[href], button, [role=button], [role=tab], [role=link], [onclick]').length;
    // Floating bars (a rounded tab bar 24px above the bottom) count as pinned to the edge too.
    const atEdge = r.top <= 64 || r.bottom >= vh - 64;
    if (atEdge && r.width >= vw * 0.9 && r.height < vh * 0.2 && controls >= 3
        && !el.querySelector('input:not([type=hidden]), textarea, select')
        && q.text(el, 400).length <= controls * 18) continue;
    // A full-screen backdrop: the dialog is its largest visible child with text.
    if (share > 0.85) {
      const child = Array.from(el.querySelectorAll('div, section, aside, form')).filter((c) => q.visible(c) && q.text(c, 5))
        .map((c) => [c, area(c.getBoundingClientRect())]).filter(([, a]) => a < vw * vh * 0.85).sort((a, b) => b[1] - a[1])[0];
      consider(child ? child[0] : el, 'backdrop');
    } else if (share > 0.08 && q.text(el, 5)) {
      consider(el, 'fixed');
    }
  }
  return out.slice(0, 3);
}
"""

FORM_FEEDBACK = r"""
() => {
  const q = window.__leanqa;
  const invalid = document.querySelectorAll(':invalid:not(form):not(fieldset), [aria-invalid="true"]').length;
  let messages = 0;
  for (const el of document.querySelectorAll('[role=alert],.error,.errors,.invalid-feedback,.field-error,.form-error,.help-block.error,.text-danger,.is-invalid,.error-message,[class*="error" i]')) {
    if (q.visible(el) && q.text(el, 5)) messages++;
  }
  return { invalid, messages, xss: window.__leanqa ? window.__leanqa.xss : 0 };
}
"""

FOCUS_INFO = r"""
() => {
  const q = window.__leanqa;
  const el = document.activeElement;
  if (!el || el === document.body || el === document.documentElement) return null;
  const s = getComputedStyle(el);
  const outline = s.outlineStyle !== 'none' && parseFloat(s.outlineWidth) > 0;
  const shadow = s.boxShadow && s.boxShadow !== 'none';
  return { selector: q.path(el), tag: el.tagName.toLowerCase(), text: q.text(el, 40), indicator: !!(outline || shadow),
    in_frame: el.tagName === 'IFRAME' };
}
"""

FOCUSABLE_COUNT = r"""
() => Array.from(document.querySelectorAll('a[href],button,input,select,textarea,[tabindex]'))
  .filter((el) => window.__leanqa.visible(el) && !el.disabled && el.tabIndex >= 0 && el.type !== 'hidden').length
"""

HIGHLIGHT_ON = r"""
(selector) => {
  try {
    const el = document.querySelector(selector);
    if (!el) return false;
    el.scrollIntoView({ block: 'center', inline: 'nearest' });
    el.setAttribute('data-leanqa-prev-outline', el.style.outline || '');
    el.style.outline = '3px solid #ef4444';
    el.style.outlineOffset = '2px';
    return true;
  } catch (e) { return false; }
}
"""

HIGHLIGHT_OFF = r"""
(selector) => {
  try {
    const el = document.querySelector(selector);
    if (!el) return;
    el.style.outline = el.getAttribute('data-leanqa-prev-outline') || '';
    el.style.outlineOffset = '';
    el.removeAttribute('data-leanqa-prev-outline');
  } catch (e) {}
}
"""

# Applied while taking screenshots so the companion extension's overlay never ends up in evidence.
HIDE_OVERLAY = "[data-leanqa-hud]{display:none !important}"

HUD = r"""
(payload) => { try { window.postMessage(Object.assign({ source: 'leanqa' }, payload), '*'); } catch (e) {} }
"""

# Everything on the page a person could click that is not a plain link: buttons, tabs, menu items, toggles, elements
# with click handlers or a pointer cursor. Looks into open shadow roots and same-origin frames. Each element is
# marked with data-leanqa-act so it can be found again; ``sig`` finds it after the page was reloaded.
ACTIONS = r"""
(opts) => {
  const q = window.__leanqa;
  opts = opts || {};
  // Developer tools left in the page (a QA panel that jumps the account to another state): never clicked.
  const devWord = /^\s*\[?(qa|dev|debug)\b|\[(dev|debug|qa)\]/i;
  const devtool = (el, label) => {
    if (devWord.test(label)) return true;
    let node = el.parentElement;
    for (let i = 0; node && i < 5; i++, node = node.parentElement) {
      if (getComputedStyle(node).position !== 'fixed') continue;
      return Array.from(node.querySelectorAll('button')).some((b) => devWord.test((b.innerText || '').trim()));
    }
    return false;
  };
  const danger = /delete|remove|destroy|erase|\bpay\b|payment|purchase|\bbuy\b|checkout|place order|order now|unsubscribe|subscribe|install|log ?out|sign ?out|deactivate|cancel (account|subscription|order)|send (code|sms|otp)|resend|get code|supprimer|eliminar|löschen/i;
  // Labels that say "this changes data" (Mark done, Dismiss, Send...): the same list as engine.sidefx.WRITE_LABEL.
  const writeWord = /__WRITE_LABEL__/i;
  const SEL = 'button, input[type=button], [role=button], [role=tab], [role=menuitem], [role=menuitemradio], ' +
    '[role=menuitemcheckbox], [role=switch], [role=option], [role=treeitem], [role=link], summary, a:not([href]), ' +
    'a[href^="#"], a[href^="javascript:" i], [onclick], [aria-haspopup]:not([aria-haspopup=false]), [aria-expanded], ' +
    '[aria-controls], [data-bs-toggle], [data-toggle]';
  const out = [];
  const taken = new Set();
  let n = opts.start || 0;
  const regionOf = (el) => {
    const r = el.closest('[role=dialog], [role=alertdialog], dialog, [aria-modal=true]');
    if (r) return 'dialog';
    if (el.closest('header, [role=banner]')) return 'header';
    if (el.closest('nav, [role=navigation], [role=tablist][class*=bar i], [class*=tabbar i], [class*=bottom-nav i], [class*=navbar i]')) return 'nav';
    if (el.closest('footer, [role=contentinfo]')) return 'footer';
    // A bar pinned across the top or bottom of the screen (an app's tab bar or toolbar) is on every page.
    for (let node = el.parentElement; node && node !== document.body; node = node.parentElement) {
      const s = getComputedStyle(node);
      if (s.position !== 'fixed' && s.position !== 'sticky') continue;
      const r = node.getBoundingClientRect();
      if (r.width >= innerWidth * 0.9 && r.height < innerHeight * 0.2 && (r.top <= 64 || r.bottom >= innerHeight - 64)) return 'nav';
      // A small box fixed on screen (a floating button, a chat or developer widget) is the same on every page.
      if (s.position === 'fixed' && r.width < innerWidth * 0.5 && r.height < innerHeight * 0.5) return 'float';
      break;
    }
    return 'main';
  };
  const labelOf = (el) => {
    let t = (q.text(el, 60) || el.value || el.getAttribute('aria-label') || el.getAttribute('title') || '').trim();
    if (!t) {
      const by = el.getAttribute('aria-labelledby');
      if (by) t = by.split(/\s+/).map((id) => { const x = el.getRootNode().getElementById?.(id) || document.getElementById(id); return x ? q.text(x, 40) : ''; }).join(' ').trim();
    }
    if (!t) { const img = el.querySelector('img[alt], svg title'); if (img) t = (img.getAttribute('alt') || img.textContent || '').trim(); }
    if (!t) { const use = el.querySelector('use'); if (use) t = (use.getAttribute('href') || use.getAttribute('xlink:href') || '').split('#').pop(); }
    if (!t) { const cls = typeof el.className === 'string' ? el.className : ''; const m = cls.match(/(?:icon|btn|button)[-_]([a-z]+)/i); if (m) t = m[1]; }
    return t.slice(0, 60);
  };
  const groupOf = (el) => {
    const cls = (node) => (typeof node.className === 'string' ? node.className : '').split(/\s+/).filter((c) => c && !/\d/.test(c)).sort().slice(0, 4).join('.');
    const p = el.parentElement;
    return `${el.tagName}.${cls(el)}<${p ? p.tagName + '.' + cls(p) : ''}`;
  };
  const covered = (el) => {
    const r = el.getBoundingClientRect();
    const x = r.left + r.width / 2, y = r.top + r.height / 2;
    if (x < 0 || y < 0 || x > innerWidth || y > innerHeight) return false;  // off screen: Playwright scrolls to it
    const top = (el.getRootNode().elementFromPoint ? el.getRootNode() : document).elementFromPoint(x, y);
    return !!top && top !== el && !el.contains(top) && !top.contains(el);
  };
  // A control nobody can reach right now: in a closed dialog or panel, inert, hidden from assistive technology,
  // faded out by a parent, or in a drawer slid off the screen. It is tested once its panel is open.
  const unreachable = (el) => {
    if (el.closest('[inert], [aria-hidden=true], dialog:not([open]), [hidden], details:not([open]) > :not(summary)')) return true;
    for (let node = el.parentElement; node && node !== document.body; node = node.parentElement) {
      const s = getComputedStyle(node);
      if (Number(s.opacity) < 0.05 || s.visibility === 'hidden' || s.display === 'none') return true;
    }
    const r = el.getBoundingClientRect();
    const width = Math.max(innerWidth, document.documentElement.scrollWidth);
    return r.right <= 0 || r.bottom + scrollY <= 0 || r.left >= width;
  };
  const add = (el, frame, how) => {
    if (taken.has(el) || out.length >= (opts.max || 150)) return;
    for (const t of taken) if (t.contains(el) || el.contains(t)) return;
    if (el.closest('[data-leanqa-hud]') || el.disabled || el.getAttribute('aria-disabled') === 'true') return;
    if (!q.visible(el) || unreachable(el)) return;
    // For screen readers only (a skip link) or cut out of view by its panel: nobody can click it now.
    if (q.srOnly(el) || q.clipped(el)) return;
    const tag = el.tagName.toLowerCase();
    const form = el.closest('form');
    const submit = !!form && (el.type === 'submit' || (tag === 'button' && !el.getAttribute('type')));
    if (submit && !opts.withSubmit) return;  // the form tests submit forms
    const href = el.getAttribute('href') || '';
    taken.add(el);
    const id = String(n++);
    el.setAttribute('data-leanqa-act', id);
    const label = labelOf(el);
    const role = el.getAttribute('role') || (tag === 'summary' ? 'button' : tag === 'a' ? 'link' : tag === 'input' ? 'button' : tag);
    const region = regionOf(el);
    const r = el.getBoundingClientRect();
    out.push({ id, frame, how, tag, role, label, region, group: groupOf(el), href,
      sig: `${role}|${label.toLowerCase().replace(/\d+/g, '#')}|${region}`,
      writes: writeWord.test(label) || writeWord.test(el.getAttribute('aria-label') || '') || writeWord.test(el.getAttribute('title') || ''),
      danger: danger.test(label) || danger.test(el.getAttribute('aria-label') || '') || danger.test(href) || devtool(el, label),
      popup: el.getAttribute('aria-haspopup') || (el.getAttribute('data-bs-toggle') || el.getAttribute('data-toggle') || ''),
      expanded: el.getAttribute('aria-expanded'), covered: covered(el), submit,
      inForm: !!form, x: Math.round(r.left), y: Math.round(r.top), w: Math.round(r.width), h: Math.round(r.height) });
  };
  const scan = (root, frame) => {
    for (const el of root.querySelectorAll(SEL)) add(el, frame, 'role');
    // A pointer cursor that starts on this element (not inherited) usually means a click handler.
    const all = root.querySelectorAll('div, span, li, img, svg, i, p, section, article, td, tr, label');
    for (let i = 0; i < all.length && i < 5000; i++) {
      const el = all[i];
      if (el.matches('label') && el.control) continue;
      const s = getComputedStyle(el);
      if (s.cursor !== 'pointer') continue;
      const parent = el.parentElement;
      if (parent && getComputedStyle(parent).cursor === 'pointer') continue;
      if (el.querySelector('a[href]:not([href^="#"]), input, select, textarea')) continue;
      if (el.closest('a[href]:not([href^="#"])')) continue;
      add(el, frame, 'pointer');
    }
    for (const host of root.querySelectorAll('*')) if (host.shadowRoot) scan(host.shadowRoot, frame);
  };
  const root = opts.root ? document.querySelector(opts.root) : document;
  if (!root) return [];
  scan(root, '');
  if (!opts.root) {
    for (const f of document.querySelectorAll('iframe')) {
      try { const d = f.contentDocument; if (d && q.visible(f)) scan(d, q.path(f)); } catch (e) {}
    }
  }
  return out;
}
"""

ACTIONS = ACTIONS.replace("__WRITE_LABEL__", sidefx.WRITE_LABEL_JS)  # one list for the browser and for Python

# Status messages showing now (role=status, a polite live region: "Saved", "No results", "Signing you in"): not
# errors, but what the app last told the person. Short ones only, newest last. A promotional banner that happens to
# be a live region ("Your plan renews soon. Review email notifications →") is not a status: regions named like a
# banner, a promotion or a call to action are left out, and so is the text of links and buttons inside a region.
VISIBLE_STATUS = r"""
() => {
  const q = window.__leanqa;
  const out = [];
  const promo = /banner|promo|cta|call-to-action|announce|marketing|upsell|upgrade/i;
  for (const el of q.deepAll('[role=status],[aria-live=polite]')) {
    if (el.closest('[data-leanqa-hud]') || !q.shown(el)) continue;
    if (el.querySelector('form, main, nav, input, select, textarea')) continue;
    if (el.closest('a, button')) continue;
    let named = false;
    for (let node = el; node && node !== document.body; node = node.parentElement)
      if (promo.test(typeof node.className === 'string' ? node.className : '') || promo.test(node.id || '')) named = true;
    if (named) continue;
    const copy = el.cloneNode(true);
    copy.querySelectorAll('a, button, [role=button], [role=link]').forEach((n) => n.remove());
    const text = (copy.textContent || '').replace(/\s+/g, ' ').trim();
    if (text.length >= 3 && text.length <= 200 && !out.includes(text)) out.push(text);
  }
  return out.slice(-2);
}
"""

# Is a text on the page where a person can read it? "shown", "hidden" (in the page's text, but every place it
# stands is faded out, cut off, off the page or for screen readers only) or "absent". Whitespace and case are
# not compared.
TEXT_SHOWN = r"""
(needle) => {
  const q = window.__leanqa;
  const leaves = q.textLeaves(needle);
  if (leaves === null) return 'absent';
  return leaves.some(q.shown) ? 'shown' : 'hidden';
}
"""

# The smallest shown element that holds every word and number of a text in any order and format: "Chicken Kebab
# x40" is found in "40 × Chicken Kebab". Quantity marks (x40, 40x, ×, *) count as the number alone. Needs two
# words or more; the element's text may not be much longer than the wanted one. "" when none.
TEXT_LOOSE = r"""
(wanted) => {
  const q = window.__leanqa;
  const tokens = (t) => (t || '').toLowerCase().replace(/(\d)\s*[x×*](?!\p{L})/gu, '$1 ')
    .replace(/(^|[^\p{L}])[x×*]\s*(?=\d)/gu, '$1 ').split(/[^\p{L}\p{N}]+/u).filter(Boolean);
  const want = [...new Set(tokens(wanted))];
  if (want.length < 2 || !document.body) return '';
  const limit = Math.max(80, 3 * wanted.length);
  let best = '';
  for (const el of document.body.querySelectorAll('*')) {
    if (/^(STYLE|SCRIPT|TEMPLATE|NOSCRIPT)$/.test(el.tagName)) continue;
    const text = q.content(el).replace(/\s+/g, ' ').trim();
    if (!text || text.length > limit || (best && text.length >= best.length)) continue;
    const have = new Set(tokens(text));
    if (want.every((t) => have.has(t)) && q.shown(el)) best = text;
  }
  return best;
}
"""

# A box of no size whose content is drawn (a chat widget's shadow host, a wrapper of fixed children): a person
# sees the widget, so a check that waits for the host is satisfied. Playwright's is_visible says no.
DRAWN_HOST = r"""
(el) => {
  const q = window.__leanqa;
  const r = el.getBoundingClientRect();
  if (r.width >= 1 && r.height >= 1) return false;
  if (getComputedStyle(el).display === 'none' || getComputedStyle(el).visibility === 'hidden') return false;
  let seen = 0;
  for (const root of [el.shadowRoot, el].filter(Boolean)) {
    for (const child of root.querySelectorAll('*')) {
      if (++seen > 400) return false;
      const b = child.getBoundingClientRect();
      if (b.width >= 1 && b.height >= 1 && (!q || q.shown(child))) return true;
    }
  }
  return false;
}
"""
# Why an element that is in the page is not visible ("" when it is), for a check that waited for it.
HIDDEN_BY = r"""(el) => { const q = window.__leanqa; return q ? q.hiddenBy(el) : ''; }"""
# The wizard step a hidden element is on, and what shows it (see q.stepOf); null when not on such a step.
STEP_OF = r"""(el) => { const q = window.__leanqa; return q && q.stepOf ? q.stepOf(el) : null; }"""

# Whether a shown text is anything more than what the scenario typed, echoed back (a chat bubble with the
# visitor's own message). "app": a shown place whose text is not one of the typed values; "echo": shown only in
# places whose text is a typed value (give or take a short label); "none": not shown at all.
TEXT_BEYOND_TYPED = r"""
([needle, typed]) => {
  const q = window.__leanqa;
  const norm = (t) => (t || '').replace(/\s+/g, ' ').trim().toLowerCase();
  const leaves = (q.textLeaves(needle) || []).filter(q.shown);
  if (!leaves.length) return 'none';
  const mine = typed.map(norm).filter(Boolean);
  const echo = (el) => { const t = norm(el.innerText || el.textContent); return mine.some((m) => t.includes(m) && t.length <= m.length + 24); };
  return leaves.some((el) => !echo(el)) ? 'app' : 'echo';
}
"""

# Where a text stands, for a failed check: the box and styles of the first place it stands, and why it is hidden.
TEXT_BOX = r"""
(needle) => {
  const q = window.__leanqa;
  const leaves = q.textLeaves(needle);
  if (!leaves || !leaves.length) return null;
  return q.box(leaves.find(q.shown) || leaves[0]);
}
"""

# The text of each matched element a person can read (see q.shown); elements that are not drawn are left out.
SHOWN_TEXTS = r"""
(els) => {
  const q = window.__leanqa;
  return els.filter((e) => q.shown(e) || Array.from(e.children).some(q.shown)).map((e) => q.content(e));
}
"""

# Is a text on the page only inside a form field (round 24): a textarea, a text input (its value or default) or a
# composer box? Then a text check does not count it as shown, and its failure says so. true / false.
TEXT_IN_FIELD = r"""
(needle) => {
  const q = window.__leanqa;
  const norm = (t) => (t || '').replace(/\s+/g, ' ').toLowerCase().trim();
  needle = norm(needle);
  if (!needle) return false;
  for (const root of [document, ...q.roots()]) {
    for (const el of root.querySelectorAll('textarea, input, [contenteditable]')) {
      if (!q.fieldEl(el)) continue;
      const own = el.tagName === 'TEXTAREA' || el.tagName === 'INPUT';
      const text = own ? (el.value || '') + ' ' + (el.defaultValue || '') : (el.innerText || el.textContent || '');
      if (norm(text).includes(needle)) return true;
    }
  }
  return false;
}
"""

# Is this element a form field (see q.fieldEl)? For a lookup by Playwright's text engine, which matches a textarea
# by its default content and a composer box by its words.
IS_FIELD = r"""(el) => { const q = window.__leanqa; return !!(q && q.fieldEl(el)); }"""

# A loading screen that is on screen right now ("" when none): something busy (aria-busy, a progress bar) or a
# large box with no controls whose words say it is loading. Its text, so a wait can say what it waited for.
LOADING = r"""
() => {
  const q = window.__leanqa;
  const words = /\b(loading|please wait|one moment|preparing|signing you in|redirecting)\b|…\s*$|\.\.\.\s*$/i;
  const big = (el) => { const r = el.getBoundingClientRect(); return r.width * r.height >= innerWidth * innerHeight * 0.25; };
  for (const el of document.querySelectorAll('[aria-busy=true], [role=progressbar], [role=status], [class*=loading i], [class*=loader i], [class*=spinner i], [class*=splash i], [id*=loading i], [id*=loader i], [role=dialog], [aria-modal=true], body *')) {
    if (el.closest('[data-leanqa-hud]') || !q.visible(el) || q.hiddenTree(el)) continue;
    const text = q.text(el, 120);
    const controls = el.querySelectorAll('button, a[href], input:not([type=hidden]), select, textarea').length;
    if (controls) continue;
    if (el.getAttribute('aria-busy') === 'true' && big(el)) return text || 'busy';
    if (el.getAttribute('role') === 'progressbar') {
      // A bar with a value (step 2 of 4, an upload at 40%) is progress, not a loader, unless it is busy or sits on
      // a layer over the page. A bar with no value is a loader when it says it is loading, or stands alone in a
      // large, otherwise empty area; next to the page's content (a chat's step indicator) it is not.
      const busy = !!el.closest('[aria-busy=true]');
      let layer = false;
      for (let a = el.parentElement; a && a !== document.body; a = a.parentElement) {
        const pos = getComputedStyle(a).position;
        if ((pos === 'fixed' || pos === 'absolute') && big(a)) { layer = true; break; }
      }
      const valued = el.hasAttribute('aria-valuenow') || (el.tagName === 'PROGRESS' && el.hasAttribute('value'));
      const area = el.parentElement || el;
      const said = text + ' ' + (el.getAttribute('aria-label') || '') + ' ' + (el.getAttribute('aria-valuetext') || '');
      const alone = big(area) && q.text(area, 200).length < 60
        && !area.querySelector('button, a[href], input:not([type=hidden]), select, textarea');
      if (busy || layer || (!valued && (alone || words.test(said)))) return text || 'progress bar';
    }
    if (text && text.length <= 80 && words.test(text) && (big(el) || getComputedStyle(el).position === 'fixed')) return text;
  }
  return '';
}
"""

# The title of a modal dialog that is open over the page ("" when none): an aria-modal box, a <dialog> opened with
# showModal(), or a role=dialog box with a backdrop that covers most of the screen.
OPEN_MODAL = r"""
() => {
  const q = window.__leanqa;
  for (const d of document.querySelectorAll('dialog[open], [role=dialog], [role=alertdialog], [aria-modal=true]')) {
    if (!q.inView(d)) continue;
    let modal = d.getAttribute('aria-modal') === 'true';
    try { modal = modal || d.matches(':modal'); } catch (e) {}
    if (!modal) {  // a role=dialog box over a full-screen backdrop
      const corner = document.elementFromPoint(4, 4);
      const box = corner && corner.getBoundingClientRect();
      modal = !!corner && !d.contains(corner) && getComputedStyle(corner).position === 'fixed'
        && box.width >= innerWidth * 0.9 && box.height >= innerHeight * 0.9;
    }
    if (!modal) continue;
    const by = d.getAttribute('aria-labelledby');
    const named = by && document.getElementById(by);
    return ((named && q.text(named, 80)) || d.getAttribute('aria-label') || (d.querySelector('h1, h2, h3') || {}).textContent
      || q.text(d, 60) || 'dialog').trim().slice(0, 80);
  }
  return '';
}
"""

# What lies on top of a control at its centre, when Playwright says something intercepts its clicks.
COVERER = r"""
(sel) => {
  const el = document.querySelector(sel);
  if (!el) return null;
  const q = window.__leanqa;
  // Not meant to be seen: for screen readers only, inert or cut off by its panel. Nothing "covers" it.
  const hidden = !!(q && (q.srOnly(el) || q.clipped(el) || q.hiddenTree(el)));
  const r = el.getBoundingClientRect();
  const top = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2);
  if (!top) return { offscreen: true, hidden };
  const box = top.getBoundingClientRect();
  const cls = typeof top.className === 'string' ? top.className.trim().split(/\s+/).slice(0, 3).join('.') : '';
  // A dialog that is open on purpose and lies over the page: the page behind it is not reachable, by design.
  let modal = '';
  for (const d of document.querySelectorAll('dialog[open], [role=dialog], [role=alertdialog], [aria-modal=true]')) {
    if (!q || !q.inView(d) || d.contains(el)) continue;
    const backdrop = d.parentElement && d.parentElement !== document.body ? d.parentElement : d;
    if (d.contains(top) || backdrop.contains(top) || d.matches('dialog[open]:modal') || d.getAttribute('aria-modal') === 'true') {
      const named = d.getAttribute('aria-labelledby') && document.getElementById(d.getAttribute('aria-labelledby'));
      modal = ((named && q.text(named, 80)) || d.getAttribute('aria-label') || (d.querySelector('h1, h2, h3') || {}).textContent
        || q.text(d, 60) || 'dialog').trim().slice(0, 80);
      break;
    }
  }
  return { tag: top.tagName.toLowerCase(), id: top.id || '', cls, w: Math.round(box.width), h: Math.round(box.height),
           hud: !!top.closest('[data-leanqa-hud], leanqa-hud') || top.tagName.toLowerCase() === 'leanqa-hud',
           inside: el.contains(top) || top.contains(el), hidden, modal };
}
"""

# Is the control the selected half of a toggle (Monthly / Yearly, a tab, the checked radio)? Then clicking it is
# expected to do nothing. Returns the selector of an unselected sibling to try instead, or "" when there is none.
SELECTED = r"""
(sel) => {
  const el = document.querySelector(sel);
  if (!el) return null;
  const on = (x) => x.getAttribute('aria-pressed') === 'true' || x.getAttribute('aria-selected') === 'true'
    || (x.getAttribute('aria-current') && x.getAttribute('aria-current') !== 'false')
    || x.getAttribute('aria-checked') === 'true' || (x.matches('input[type=radio]') && x.checked)
    || !!x.querySelector('input[type=radio]:checked');
  if (!on(el)) return null;
  const group = el.closest('[role=group], [role=tablist], [role=radiogroup], [role=menubar], fieldset') || el.parentElement;
  const sibling = group && Array.from(group.querySelectorAll('button, [role=button], [role=tab], [role=radio], input[type=radio], [aria-pressed]'))
    .find((x) => x !== el && !el.contains(x) && !x.contains(el) && !on(x) && !x.disabled && window.__leanqa.visible(x));
  if (!sibling) return { sibling: '' };
  sibling.setAttribute('data-leanqa-sibling', '1');
  return { sibling: '[data-leanqa-sibling="1"]', label: (sibling.innerText || sibling.getAttribute('aria-label') || '').trim().slice(0, 40) };
}
"""

# Counts what changes in the page after a click (nodes added or removed, attributes that show or hide things).
WATCH_START = r"""
(sel) => {
  const q = window.__leanqa;
  if (q.watch) q.watch.disconnect();
  q.changes = 0;
  q.firstChange = '';
  const clicked = sel ? document.querySelector(sel) : null;
  q.watch = new MutationObserver((list) => {
    for (const m of list) {
      const t = m.target.nodeType === 1 ? m.target : m.target.parentElement;
      if (t && t.closest && t.closest('[data-leanqa-hud]')) continue;
      if (m.type === 'attributes' && /^data-leanqa/.test(m.attributeName || '')) continue;
      // Nodes added right under <html> (next to <body>) are browser-extension layers, not the app's page.
      if (m.type === 'childList' && t === document.documentElement) continue;
      // The pressed control restyling itself (a ripple, an active class) is feedback, not an effect.
      if (clicked && m.type === 'attributes' && /^(class|style)$/.test(m.attributeName || '') && clicked.contains(t)) continue;
      if (!q.firstChange) q.firstChange = m.type + (m.attributeName ? ' ' + m.attributeName : '') + ' on ' + (t ? t.tagName.toLowerCase() + (t.id ? '#' + t.id : '') : '?');
      q.changes++;
    }
  });
  const opts = { subtree: true, childList: true, attributes: true, characterData: true };
  q.watch.observe(document.documentElement, opts);
  const deep = (root) => { for (const el of root.querySelectorAll('*')) if (el.shadowRoot) { q.watch.observe(el.shadowRoot, opts); deep(el.shadowRoot); } };
  deep(document);
  q.focusBefore = document.activeElement;
  // What a click hands to the browser or the system (share sheet, clipboard, a new window) is an effect too.
  if (!q.wrapped) {
    q.wrapped = true;
    const wrap = (obj, name) => {
      if (!obj || typeof obj[name] !== 'function') return;
      const original = obj[name].bind(obj);
      try { obj[name] = (...args) => { q.changes++; q.handed = name; return original(...args); }; } catch (e) {}
    };
    wrap(navigator, 'share');
    wrap(navigator.clipboard, 'writeText');
    wrap(navigator.clipboard, 'write');
    wrap(window, 'open');
  }
  q.handed = '';
  return true;
}
"""

WATCH_STOP = r"""
() => {
  const q = window.__leanqa;
  if (q.watch) { q.watch.disconnect(); q.watch = null; }
  return { changes: q.changes || 0, handed: q.handed || '', first: q.firstChange || '', text: (document.body ? document.body.innerText.length : 0) };
}
"""

# Could a person really click this element just now? (Faded out, click-through, or scrolled away from: no.)
REALLY_CLICKABLE = r"""
(sel) => {
  const el = document.querySelector(sel);
  if (!el || !window.__leanqa.visible(el)) return false;
  let opacity = 1;
  for (let n = el; n && n.nodeType === 1; n = n.parentElement) {
    const s = getComputedStyle(n);
    opacity *= parseFloat(s.opacity || '1');
    if (s.visibility === 'hidden') return false;
  }
  return opacity > 0.1 && getComputedStyle(el).pointerEvents !== 'none';
}
"""

# Is this the current item of its menu? (aria-current, an "active" class, or the one styled unlike its siblings.)
CURRENT_ITEM = r"""
(sel) => {
  const el = document.querySelector(sel);
  if (!el) return false;
  if (el.matches('[aria-current]:not([aria-current=false]), [aria-selected=true], [data-active=true], [class~=active]')) return true;
  const cls = (x) => (typeof x.className === 'string' ? x.className : '').trim();
  const group = el.parentElement ? Array.from(el.parentElement.children).filter((c) => c.tagName === el.tagName) : [];
  if (group.length < 3) return false;
  const others = group.filter((c) => c !== el).map(cls);
  return others.every((c) => c === others[0]) && cls(el) !== others[0];
}
"""

# Buttons and links that are clearly for developers ("[DEV] ...", "debug", "skip login", "without login"), and
# developer widgets a framework leaves in the page when debug mode is on (Laravel Debugbar, Symfony's toolbar and
# dumps, Xdebug output, Telescope or Clockwork links, an Ignition or Whoops error page). Words that only start like a
# developer tag ("Dev's Special", "QA Burger", dev.user@example.com) are content, not controls.
DEBUG_CONTROLS = r"""
(names) => {
  const q = window.__leanqa;
  // Names of people and records the app's own API returned (a test user called "QA Login"): data, wherever shown.
  const known = new Set((names || []).map((n) => String(n).trim().toLowerCase()));
  // The control that opens the account menu shows who is signed in: a name, not a developer tool.
  const account = (el) => !!el.closest('[class*=avatar i], [class*=account i], [class*=profile i], [class*=user-menu i], [class*=usermenu i], [class*=user_menu i], [data-user], [aria-label*=account i], [aria-label*=profile i]')
    || ((el.hasAttribute('aria-haspopup') || el.hasAttribute('aria-expanded')) && !!el.querySelector('img, svg, [class*=avatar i], [class*=initial i]'));
  const segment = (a, word) => { try { return new URL(a.href, location.href).pathname.split('/').includes(word); } catch (e) { return false; } };
  const words = /^\s*\[(dev|debug|test|qa)\]|^\s*(qa|dev|debug)\s*(mode|panel|tools?|only|menu|login|bypass)\b|\b(debug mode|debug panel|dev only|test only|bypass (login|auth|sign[- ]?in|payment|checks?)|skip (login|sign[- ]?in|auth))\b|without (login|sign[- ]?in)/i;
  const out = [];
  const seen = new Set();
  // Text that comes from data (a visitor called "QA Free Test" in a list of conversations) is not a control's name.
  const dataRow = (el) => el.closest('td, th, tr, tbody, [role=row], [role=gridcell], [role=cell], [role=listitem], [role=option], [role=treeitem]')
    || (el.closest('li') && el.closest('li').parentElement && el.closest('li').parentElement.children.length > 3
        && !el.closest('nav, header, [role=menu], [role=menubar], [role=toolbar]'));
  // One of three or more look-alike items (menu cards, product tiles): its text is data.
  const shape = (n) => n.tagName + '.' + (typeof n.className === 'string' ? n.className.trim().split(/\s+/).sort().join('.') : '');
  const repeated = (el) => {
    for (let node = el, i = 0; node && node.parentElement && i < 4; node = node.parentElement, i++) {
      const same = Array.from(node.parentElement.children).filter((c) => shape(c) === shape(node));
      if (same.length >= 3) return true;
    }
    return false;
  };
  const describe = (el, text, match, kind) => {
    const tag = el.tagName.toLowerCase();
    const id = el.id ? '#' + el.id : '';
    const cls = (typeof el.className === 'string' ? el.className : '').trim().split(/\s+/).filter(Boolean).slice(0, 3).map((c) => '.' + c).join('');
    const href = tag === 'a' ? el.getAttribute('href') || '' : '';
    const section = el.closest('section, form, nav, header, footer, [role=dialog], [id]');
    const heading = section && section !== el ? (section.querySelector('h1, h2, h3, legend')?.textContent || '').trim().slice(0, 60) : '';
    return { text, match, element: `<${tag}${id}${cls}>`, href, section: heading, kind, selector: q.path ? q.path(el) : '' };
  };
  for (const el of document.querySelectorAll('button, a[href], [role=button]')) {
    if (!q.visible(el) || el.closest('[data-leanqa-hud]') || dataRow(el) || repeated(el)) continue;
    const text = (q.text(el, 80) || el.getAttribute('aria-label') || '').trim();
    if (!text || text.includes('@')) continue;  // an email address is someone's account, not a developer control
    if (known.has(text.toLowerCase()) || account(el)) continue;
    const match = text.match(words);
    if (!match || seen.has(text)) continue;
    seen.add(text);
    out.push(describe(el, text, match[0].trim(), 'control'));
  }
  const widgets = [
    ['.phpdebugbar, [class^="phpdebugbar"]', 'Laravel Debugbar'],
    ['.sf-toolbar, .sf-toolbarreset, [id^="sfwdt"]', 'Symfony web debug toolbar'],
    ['pre.sf-dump', 'a dump() output'],
    ['.xdebug-var-dump, .xdebug-error', 'Xdebug output'],
    ['.Whoops, #whoops-container, .whoops-container', 'a Whoops error page'],
  ];
  for (const [selector, name] of widgets) {
    const el = document.querySelector(selector);
    if (el && !el.closest('[data-leanqa-hud]') && !seen.has(name)) { seen.add(name); out.push(describe(el, name, name, 'widget')); }
  }
  // A link to the tool itself (/telescope, /clockwork/app), not any address that contains the word.
  for (const [word, name] of [['telescope', 'a link to Laravel Telescope'], ['clockwork', 'a link to Clockwork']]) {
    const el = Array.from(document.querySelectorAll('a[href*="/' + word + '"]')).find((a) => segment(a, word) && !a.closest('[data-leanqa-hud]'));
    if (el && !seen.has(name)) { seen.add(name); out.push(describe(el, name, name, 'widget')); }
  }
  if (/\bIgnition\b|^Whoops!/i.test(document.title) || document.querySelector('script[src*="ignition" i], [class*="ignition" i]')) {
    out.push(describe(document.body, 'an Ignition error page (APP_DEBUG is on)', 'Ignition', 'widget'));
  }
  return out.slice(0, 10);
}
"""

# After a click: is the control still on screen, and does it stay put while the page scrolls (fixed/sticky)?
IN_VIEW = r"""
(sel) => {
  const el = document.querySelector(sel);
  if (!el) return { inView: false, fixed: false };
  const r = el.getBoundingClientRect();
  let fixed = false;
  for (let n = el; n && n.nodeType === 1; n = n.parentElement) {
    const p = getComputedStyle(n).position;
    if (p === 'fixed' || p === 'sticky') { fixed = true; break; }
  }
  return { inView: r.bottom > 0 && r.top < innerHeight, fixed };
}
"""

# A box's clock: time readouts (0:12) and progress values, to see whether something is playing.
BOX_CLOCK = r"""
(root) => {
  const box = root ? document.querySelector(root) : document.body;
  if (!box) return null;
  const digits = (s) => s.replace(/[\u0660-\u0669]/g, (d) => String(d.charCodeAt(0) - 0x660));  // Arabic-Indic digits
  const times = (digits(box.innerText || '').match(/\b\d{1,2}:\d{2}\b/g) || []).join(' ');
  const bars = Array.from(box.querySelectorAll('[role=progressbar], progress, [aria-valuenow]'))
    .map((b) => b.getAttribute('aria-valuenow') || b.value || '').join(' ');
  const widths = Array.from(box.querySelectorAll('[style*="width"]')).map((b) => b.style.width).filter((w) => /%$/.test(w)).join(' ');
  const dashes = Array.from(box.querySelectorAll('[stroke-dasharray]')).map((c) => c.getAttribute('stroke-dasharray')).join(' ');
  return times + '|' + bars + '|' + widths + '|' + dashes;
}
"""

# Accessibility basics of a dialog that a click opened.
DIALOG_CHECK = r"""
(sel) => {
  const q = window.__leanqa;
  const el = document.querySelector(sel);
  if (!el) return null;
  const box = el.closest('[role=dialog], [role=alertdialog], dialog, [aria-modal=true]') || el;
  const byId = (ids) => (ids || '').split(/\s+/).map((id) => document.getElementById(id)).filter(Boolean).map((x) => q.text(x, 60)).join(' ');
  const name = (box.getAttribute('aria-label') || byId(box.getAttribute('aria-labelledby')) || '').trim();
  const closeWord = /close|dismiss|cancel|×|✕|✖/i;
  const closer = Array.from(box.querySelectorAll('button, [role=button], a')).some((b) =>
    q.visible(b) && (closeWord.test(q.text(b, 20)) || closeWord.test(b.getAttribute('aria-label') || '') || /close/i.test(typeof b.className === 'string' ? b.className : '')
                     || (!(b.innerText || '').trim() && !!b.querySelector('svg[class*="lucide-x" i], svg[class*="close" i], svg[class*="times" i], svg[class*="xmark" i], [class*="icon-x" i]'))));
  return { role: box.matches('[role=dialog], [role=alertdialog], dialog, [aria-modal=true]'), name,
           focusInside: box.contains(document.activeElement), closer, selector: q.path(box) };
}
"""

FOCUS_IS = r"""(sel) => { const el = document.querySelector(sel); return !!el && (document.activeElement === el || el.contains(document.activeElement)); }"""

# What one field shows after a submission: its own validity, the browser's message, and an error message tied to it
# (aria-describedby / aria-errormessage) or sitting next to it.
FIELD_FEEDBACK = r"""
(sel) => {
  const q = window.__leanqa;
  const el = document.querySelector(sel);
  if (!el) return null;
  const cls = (n) => (n && typeof n.className === 'string' ? n.className : '');
  // What the page itself marks as wrong; the browser's own constraint check is reported apart, because it only
  // shows anything when a real <form> is submitted.
  const invalid = el.getAttribute('aria-invalid') === 'true'
    || /(^|\s)(is-invalid|invalid|error|has-error|ng-invalid ng-touched)(\s|$)/i.test(cls(el) + ' ' + cls(el.parentElement));
  let message = '', linked = false;
  const ids = `${el.getAttribute('aria-describedby') || ''} ${el.getAttribute('aria-errormessage') || ''}`;
  for (const id of ids.split(/\s+/).filter(Boolean)) {
    const x = document.getElementById(id);
    if (x && q.visible(x) && q.text(x, 3)) { message = q.text(x, 160); linked = true; break; }
  }
  if (!message) {
    let box = el.parentElement;
    for (let depth = 0; depth < 3 && box && !message; depth++, box = box.parentElement) {
      for (const m of box.querySelectorAll('[role=alert], [aria-live], .error, .errors, .invalid-feedback, .field-error, .error-message, .text-danger, .help-block, [class*="error" i], [class*="invalid" i], [class*="helper" i], small')) {
        if (m === el || m.contains(el) || !q.visible(m)) continue;
        const t = q.text(m, 160);
        if (t) { message = t; linked = m.getAttribute('role') === 'alert' || m.hasAttribute('aria-live'); break; }
      }
      if (box.querySelectorAll('input, textarea, select').length > 2) break;  // grew past this field
    }
  }
  return { invalid: !!invalid, constraint: !!(el.validity && !el.validity.valid), native: el.validationMessage || '',
           message, linked, value: el.value || '' };
}
"""

SUCCESS_TEXT = r"""
() => {
  const q = window.__leanqa;
  const words = /success|saved|thank|sent|created|updated|done/i;
  for (const el of document.querySelectorAll('[role=status], [role=alert], [aria-live], .toast, .alert, .snackbar, [class*="success" i], [class*="toast" i], [class*="notif" i]')) {
    if (q.visible(el) && words.test(q.text(el, 200))) return q.text(el, 120);
  }
  return '';
}
"""

# The main button of a box that is not usable yet (disabled, aria-disabled, or drawn as "not allowed"): the box wants
# something done first (read to the end, tick every item, add an entry, answer the question...). The widest,
# lowest such button is the box's main action; pagination arrows and small icons are not.
GATES = r"""
(root) => {
  const q = window.__leanqa;
  const box = root ? document.querySelector(root) : document.body;
  if (!box) return [];
  for (const old of document.querySelectorAll('[data-leanqa-gate]')) old.removeAttribute('data-leanqa-gate');
  const width = box.getBoundingClientRect().width || innerWidth;
  const out = [];
  let n = 0;
  for (const b of box.querySelectorAll('button, [role=button], input[type=submit], input[type=button]')) {
    // Inert, hidden from assistive technology, cut off by a collapsed panel or for screen readers only: not
    // a button anyone is waiting on.
    if (!q.rendered(b) || b.closest('[data-leanqa-hud]')) continue;
    const s = getComputedStyle(b);
    // pointer-events / cursor are inherited: only a value set on the button itself says the button is off.
    const parentStyle = b.parentElement ? getComputedStyle(b.parentElement) : null;
    const ownPointer = s.pointerEvents === 'none' && !(parentStyle && parentStyle.pointerEvents === 'none');
    const ownCursor = s.cursor === 'not-allowed' && !(parentStyle && parentStyle.cursor === 'not-allowed');
    const off = b.disabled || b.getAttribute('aria-disabled') === 'true' || ownCursor || ownPointer;
    if (!off) continue;
    const r = b.getBoundingClientRect();
    const label = (q.text(b, 80) || b.value || b.getAttribute('aria-label') || '').trim();
    if (!label && r.width < 60) continue;  // an icon arrow
    if (!root && b.closest('[role=dialog], [aria-modal=true], dialog')) continue;
    // One of a list of alike items that are all disabled (a checklist shown read-only after it was done): items,
    // not the button that waits for them.
    const off2 = (x) => x.disabled || x.getAttribute('aria-disabled') === 'true';
    const twins = b.parentElement ? Array.from(b.parentElement.children).filter((c) => c !== b && c.tagName === b.tagName
      && c.getAttribute('role') === b.getAttribute('role') && q.visible(c)) : [];
    if (twins.length && twins.every(off2)) continue;
    b.setAttribute('data-leanqa-gate', String(n));
    // Wide compared to the column it sits in: mobile-first apps are a narrow column on a desktop screen.
    const column = Math.min(width, (b.parentElement && b.parentElement.getBoundingClientRect().width) || width);
    out.push({ selector: '[data-leanqa-gate="' + n + '"]', path: q.path(b), label, wide: r.width / Math.max(1, column),
               bottom: Math.round(r.bottom), id: n++ });
  }
  out.sort((a, b) => (b.wide >= 0.5) - (a.wide >= 0.5) || b.bottom - a.bottom);
  return out;
}
"""

# Why a disabled button is disabled, when the page says so: its own tooltip or description, a hint next to it, or a
# state ("current plan", "nothing to save"). Also whether it saves a form that has not been changed yet.
GATE_REASON = r"""
(sel) => {
  const b = document.querySelector(sel);
  if (!b) return { reason: '', save: false, form: false };
  const clean = (t) => (t || '').replace(/\s+/g, ' ').trim().slice(0, 160);
  const label = clean(b.innerText || b.value || b.getAttribute('aria-label'));
  const state = /\b(current|your|active|selected|installed|subscribed|owned)\b.{0,20}\b(plan|version|tier|package|subscription)?|nothing to (save|update)|no changes|up to date|already/i;
  const out = { reason: '', save: /\b(save|update|apply|publish|submit|store|confirm)\b/i.test(label),
                form: !!b.closest('form') };
  const own = [b.getAttribute('title'), b.getAttribute('data-tooltip'), b.getAttribute('data-tip'),
               b.getAttribute('data-title'), b.getAttribute('aria-description')];
  for (const id of (b.getAttribute('aria-describedby') || '').split(/\s+/).filter(Boolean)) {
    const d = document.getElementById(id);
    if (d) own.push(d.innerText || d.textContent);
  }
  if (b.getAttribute('aria-current') && b.getAttribute('aria-current') !== 'false') own.push('marked as current');
  const wrapper = b.closest('[title], [data-tooltip], [data-tip]');
  if (wrapper && wrapper !== b) own.push(wrapper.getAttribute('title') || wrapper.getAttribute('data-tooltip') || wrapper.getAttribute('data-tip'));
  const first = own.map(clean).find(Boolean);
  if (first) { out.reason = first; return out; }
  if (state.test(label)) { out.reason = 'its own label says so: ' + label; return out; }
  // A short hint right next to it (a sibling or the parent's text other than the button's own).
  let box = b.parentElement;
  const shown = (el) => (el.checkVisibility ? el.checkVisibility() : el.offsetParent !== null)
    && !el.closest('[hidden], [aria-hidden=true], dialog:not([open])');
  for (let depth = 0; depth < 2 && box && box !== document.body; depth++, box = box.parentElement) {
    // a paragraph counts only when it sits right beside the button, never elsewhere in a large container
    const kinds = depth === 0 ? 'small, .description, .hint, .help, .help-text, [role=note], [role=tooltip], p'
                              : 'small, .description, .hint, .help, .help-text, [role=note], [role=tooltip]';
    for (const el of box.querySelectorAll(kinds)) {
      if (el.contains(b) || !shown(el)) continue;
      const text = clean(el.innerText);
      if (text && text.length < 160) { out.reason = 'hint next to it: ' + text; return out; }
    }
  }
  return out;
}
"""

# Resolves once the DOM has not changed for ``quiet`` ms, or after ``max`` ms.
DOM_QUIET = r"""
({quiet, max}) => new Promise((resolve) => {
  if (!document.body) return resolve(false);
  let timer = null;
  const done = (ok) => { observer.disconnect(); clearTimeout(timer); clearTimeout(cap); resolve(ok); };
  const observer = new MutationObserver(() => { clearTimeout(timer); timer = setTimeout(() => done(true), quiet); });
  observer.observe(document.body, { subtree: true, childList: true, attributes: true, characterData: true });
  timer = setTimeout(() => done(true), quiet);
  const cap = setTimeout(() => done(false), max);
})
"""

GATE_OPEN = r"""
(sel) => {
  const b = document.querySelector(sel);
  if (!b || !window.__leanqa.visible(b)) return null;
  const s = getComputedStyle(b);
  return !(b.disabled || b.getAttribute('aria-disabled') === 'true' || s.cursor === 'not-allowed' || s.pointerEvents === 'none');
}
"""

# What a person could do inside a box to satisfy it, each marked with data-leanqa-u so it can be acted on.
UNLOCK_SCAN = r"""
(opts) => {
  const q = window.__leanqa;
  const box = opts.root ? document.querySelector(opts.root) : document.body;
  if (!box) return [];
  const gate = opts.gate ? document.querySelector(opts.gate) : null;
  for (const old of document.querySelectorAll('[data-leanqa-u]')) old.removeAttribute('data-leanqa-u');
  const closeWord = /^(×|✕|✖|x)$|close|dismiss|cancel|back/i;
  const danger = /delete|remove|destroy|\bpay\b|purchase|\bbuy\b|log ?out|sign ?out|unsubscribe/i;
  const out = [];
  let n = 0;
  const seen = new Set();
  const label = (el) => (q.text(el, 60) || el.value || el.getAttribute('aria-label') || el.getAttribute('placeholder') || el.getAttribute('title') || '').trim();
  const add = (el, kind, extra) => {
    if (seen.has(el) || (gate && (el === gate || gate.contains(el)))) return;
    seen.add(el);
    const id = String(n++);
    el.setAttribute('data-leanqa-u', id);
    out.push(Object.assign({ id, kind, label: label(el).slice(0, 60), selector: '[data-leanqa-u="' + id + '"]', tag: el.tagName.toLowerCase() }, extra || {}));
  };
  for (const el of box.querySelectorAll('input, textarea, select')) {
    if (!q.visible(el) && !(el.type === 'checkbox' || el.type === 'radio')) continue;
    if (el.disabled || el.readOnly) continue;
    const type = (el.getAttribute('type') || (el.tagName === 'INPUT' ? 'text' : el.tagName.toLowerCase())).toLowerCase();
    if (['hidden', 'submit', 'button', 'reset', 'image', 'file'].includes(type)) continue;
    // A hidden native checkbox drawn as a custom box: act on its visible label.
    const shownEl = q.visible(el) ? el : (el.closest('label') || (el.id && document.querySelector('label[for="' + CSS.escape(el.id) + '"]')));
    if (!shownEl || !q.visible(shownEl)) continue;
    if (type === 'checkbox' || type === 'radio') {
      if (shownEl !== el) shownEl.setAttribute('data-leanqa-u-for', '1');
      add(shownEl, type, { checked: el.checked, group: el.name || '' });
    } else if (el.tagName === 'SELECT') {
      add(el, 'select', { options: el.options.length, value: el.value });
    } else {
      add(el, 'input', { type, name: el.getAttribute('name') || '', placeholder: el.getAttribute('placeholder') || '',
        required: !!el.required, min: el.getAttribute('min'), max: el.getAttribute('max'),
        minlength: el.getAttribute('minlength'), maxlength: el.getAttribute('maxlength'), pattern: el.getAttribute('pattern'),
        inputmode: el.getAttribute('inputmode') || '', autocomplete: el.getAttribute('autocomplete') || '',
        filled: !!el.value });
    }
  }
  for (const el of box.querySelectorAll('[role=checkbox], [role=radio], [role=switch], [role=option], [aria-pressed], [aria-checked]')) {
    if (q.visible(el) && !el.matches('input')) add(el, 'choice', { checked: el.getAttribute('aria-checked') === 'true' || el.getAttribute('aria-pressed') === 'true' });
  }
  for (const el of box.querySelectorAll('audio, video')) add(el, 'media');
  // Scrollable areas (the box itself included): "read to the end" boxes watch their scroll position.
  const scrollers = [box, ...box.querySelectorAll('*')].filter((el) => {
    if (el.scrollHeight <= el.clientHeight + 4) return false;
    const s = getComputedStyle(el);
    return /(auto|scroll|overlay)/.test(s.overflowY) || el === document.scrollingElement;
  });
  for (const el of scrollers.slice(0, 6)) {
    if (seen.has(el)) continue;
    seen.add(el);
    const id = String(n++);
    el.setAttribute('data-leanqa-u', id);
    out.push({ id, kind: 'scroll', label: '', selector: '[data-leanqa-u="' + id + '"]', tag: el.tagName.toLowerCase(),
               left: el.scrollHeight - el.clientHeight - el.scrollTop });
  }
  // Everything else that reacts to a click: buttons, chips, cards, "reveal" tiles.
  const clickable = box.querySelectorAll('button, [role=button], [role=tab], a:not([href]), a[href^="#"], [onclick], li, div, span, label, img, svg');
  for (let i = 0; i < clickable.length && out.length < 120; i++) {
    const el = clickable[i];
    if (seen.has(el) || !q.visible(el) || el.closest('[data-leanqa-hud]')) continue;
    const isButton = el.matches('button, [role=button], [role=tab], a, [onclick]');
    if (!isButton) {
      const s = getComputedStyle(el);
      if (s.cursor !== 'pointer') continue;
      const parent = el.parentElement;
      if (parent && getComputedStyle(parent).cursor === 'pointer' && !parent.matches('body')) continue;
    }
    if (el.disabled || el.getAttribute('aria-disabled') === 'true') continue;
    if ([...seen].some((s) => s !== box && (s.contains(el) || el.contains(s)) && s.matches && s.matches('input, textarea, select, label'))) continue;
    const text = label(el);
    if (closeWord.test(text) || closeWord.test(el.getAttribute('aria-label') || '') || /close/i.test(typeof el.className === 'string' ? el.className : '')) continue;
    // An icon-only control with an X icon, or sitting in a top corner of the box, is its close button.
    if (!(el.innerText || '').trim()) {
      if (el.querySelector('svg[class*="lucide-x" i], svg[class*="close" i], svg[class*="times" i], svg[class*="xmark" i], [class*="icon-x" i]')) continue;
      const r = el.getBoundingClientRect(), b = box.getBoundingClientRect();
      const corner = r.top - b.top < 90 && (r.left - b.left < 80 || b.right - r.right < 80) && r.width < 64;
      if (corner) continue;
    }
    if (danger.test(text)) continue;
    add(el, 'click', { pressed: el.getAttribute('aria-pressed') === 'true' });
  }
  return out;
}
"""

UNLOCK_SCROLL = r"""
(sel) => {
  const el = document.querySelector(sel);
  if (!el) return false;
  const target = el === document.body ? (document.scrollingElement || document.documentElement) : el;
  target.scrollTop = target.scrollHeight;
  target.dispatchEvent(new Event('scroll', { bubbles: true }));
  return true;
}
"""

UNLOCK_MEDIA = r"""
(sel) => {
  const el = document.querySelector(sel);
  if (!el) return false;
  try { el.muted = true; const p = el.play(); if (p && p.catch) p.catch(() => {}); } catch (e) {}
  try { if (isFinite(el.duration) && el.duration > 0) el.currentTime = Math.max(0, el.duration - 0.05); } catch (e) {}
  ['play', 'timeupdate', 'ended'].forEach((t) => el.dispatchEvent(new Event(t)));
  return true;
}
"""

# The main button of a box that is already usable: the widest, lowest one that is not a close or back control.
PRIMARY = r"""
(root) => {
  const q = window.__leanqa;
  const box = root ? document.querySelector(root) : null;
  if (!box) return null;
  for (const old of document.querySelectorAll('[data-leanqa-gate]')) old.removeAttribute('data-leanqa-gate');
  const closeWord = /^(×|✕|✖|x)$|close|dismiss|cancel|back|later/i;
  const width = box.getBoundingClientRect().width || innerWidth;
  const found = Array.from(box.querySelectorAll('button, [role=button], input[type=submit]')).filter((b) => {
    if (!q.visible(b) || b.disabled || b.getAttribute('aria-disabled') === 'true') return false;
    const text = (q.text(b, 80) || b.value || b.getAttribute('aria-label') || '').trim();
    if (!text || closeWord.test(text)) return false;
    return b.getBoundingClientRect().width / width >= 0.5;
  }).sort((a, b) => b.getBoundingClientRect().bottom - a.getBoundingClientRect().bottom);
  if (!found.length) return null;
  found[0].setAttribute('data-leanqa-gate', 'primary');
  return { selector: '[data-leanqa-gate="primary"]', label: (q.text(found[0], 80) || found[0].value || '').trim(), wide: 1 };
}
"""


# --- fields that answer as you type -----------------------------------------------------------------------------
# The kind of one field (see WIDGET_OF), its value and, for a <datalist>, its choices.
FIELD_WIDGET = r"""
(el) => {
  const q = window.__leanqa;
  /*WIDGET_OF*/
  const w = widgetOf(el);
  return { widget: w ? w.kind : '', opener: w ? w.opener : '', popup: w ? w.popup : '',
    type: (el.getAttribute('type') || el.tagName).toLowerCase(), value: el.value || '',
    lang: (document.documentElement.getAttribute('lang') || '').toLowerCase(),
    options: el.list ? Array.from(el.list.options).map((o) => o.value || o.textContent.trim()).filter(Boolean).slice(0, 50) : [] };
}
""".replace("/*WIDGET_OF*/", WIDGET_OF)

# Starts noting what is added to or shown on the page, so what appears after typing can be told from what was there.
SUGGEST_WATCH = r"""
() => {
  const old = window.__leanqaSuggest;
  if (old && old.observer) old.observer.disconnect();
  const state = { added: new Set(), changed: new Set() };
  state.observer = new MutationObserver((list) => {
    for (const m of list) {
      if (state.added.size + state.changed.size > 600) return;
      if (m.type === 'childList') { for (const n of m.addedNodes) if (n.nodeType === 1) state.added.add(n); }
      else if (m.target.nodeType === 1) state.changed.add(m.target);
    }
  });
  if (document.body) state.observer.observe(document.body, { subtree: true, childList: true, attributes: true,
    attributeFilter: ['style', 'class', 'hidden', 'aria-expanded', 'aria-hidden'] });
  Object.defineProperty(window, '__leanqaSuggest', { value: state, configurable: true, enumerable: false, writable: true });
}
"""

# The suggestions a field shows now, each marked with data-leanqa-s so it can be clicked: the list the field points
# to (aria-controls/owns), else a known library's list, else a list that appeared next to the field since
# SUGGEST_WATCH. ``empty``: the list says "no results"; ``loading``: it is still searching or wants more letters
# (``min``: how many).
SUGGESTIONS = r"""
(el, opts) => {
  const q = window.__leanqa;
  opts = opts || {};
  const watch = window.__leanqaSuggest;
  if (opts.stop && watch && watch.observer) watch.observer.disconnect();
  for (const old of document.querySelectorAll('[data-leanqa-s]')) old.removeAttribute('data-leanqa-s');
  for (const old of document.querySelectorAll('[data-leanqa-m]')) old.removeAttribute('data-leanqa-m');
  const none = /no (results?|matches|options|data|items|suggestions)|nothing (was )?found|not found|no .{1,30} found|keine (ergebnisse|treffer)|aucun résultat|sin resultados|ningún|nessun/i;
  const loading = /loading|searching|please (enter|type)|enter \d+ or more|\d+ or more characters|type to search|start typing|cargando|buscando|chargement|recherche en cours|lädt|wird geladen/i;
  const placeholder = /^\s*(--|—|\.\.\.|…|select\b|choose|pick one|please (select|choose)|none$|seleccion|wähle|choisir)/i;
  const cls = (n) => (n && typeof n.className === 'string') ? n.className : '';
  const off = (n) => n.getAttribute('aria-disabled') === 'true' || n.hasAttribute('disabled')
    || /(^|\s|-)(disabled|is-disabled|ui-state-disabled)(\s|$)/.test(cls(n)) || /results__group|__message|optgroup|dropdown-header/.test(cls(n))
    || n.getAttribute('role') === 'group' || n.getAttribute('role') === 'separator';
  const noise = (n) => !!n.closest('[data-leanqa-hud], [role=alert], [role=status]:not([role=listbox] *), .error, .errors, .invalid-feedback, .help-block, .form-error, .field-error, .woocommerce-error, .notice, .toast, .tooltip')
    || /(^|\s|-|_)(error|invalid|feedback|tooltip|toast|snackbar|notice|alert|counter|hint)(\s|$|-|_)/i.test(cls(n));
  const r0 = el.getBoundingClientRect();
  const near = (n) => { const r = n.getBoundingClientRect();
    return r.top < r0.bottom + 520 && r.bottom > r0.top - 520 && r.left < r0.right + 420 && r.right > r0.left - 420; };
  let empty = false, busy = false, min = 0;
  const judge = (items) => {
    const out = [];
    for (const it of items) {
      if (!it || it === el || it.contains(el) || !q.visible(it)) continue;
      const t = q.text(it, 100);
      if (!t) continue;
      if (t.length < 90 && none.test(t)) { empty = true; it.setAttribute('data-leanqa-m', '1'); continue; }
      if (t.length < 90 && loading.test(t)) { busy = true; it.setAttribute('data-leanqa-m', '1'); const m = t.match(/(\d+)/); if (m) min = Math.max(min, +m[1]); continue; }
      if (off(it) || placeholder.test(t)) continue;
      out.push(it);
    }
    return out;
  };
  const optionsIn = (box) => {
    const opts_ = box.querySelectorAll('[role=option]');
    if (opts_.length) return Array.from(opts_);
    return Array.from(box.querySelectorAll(':scope > li, :scope > ul > li, :scope > a, :scope > div'));
  };
  let items = [], source = '';
  // 1. The list the field (or its combobox) points to.
  const ids = [opts.popup, el.getAttribute('aria-controls'), el.getAttribute('aria-owns')];
  const wrap = el.closest('[role=combobox]');
  if (wrap && wrap !== el) ids.push(wrap.getAttribute('aria-controls'), wrap.getAttribute('aria-owns'));
  for (const id of ids.filter(Boolean)) {
    for (const one of id.split(/\s+/)) {
      const box = document.getElementById(one);
      if (box && q.visible(box)) { items = judge(optionsIn(box)); if (items.length) { source = 'aria'; break; } }
    }
    if (items.length) break;
  }
  // 2. A known library's list (they render it at the end of <body>).
  const known = ['.select2-container--open .select2-results__option', '.ui-autocomplete .ui-menu-item', '.tt-menu .tt-suggestion',
    '.awesomplete > ul > li', '.choices.is-open .choices__list--dropdown .choices__item', '.ts-dropdown .option',
    '.MuiAutocomplete-popper [role=option]', '.MuiAutocomplete-listbox li', '[id^="react-select-"][id*="-option-"]',
    '.pac-container .pac-item', '.autocomplete-suggestions .autocomplete-suggestion', '.easy-autocomplete-container li',
    '.chosen-container.chosen-with-drop .chosen-results li', '.nice-select.open .option',
    '.bootstrap-select.show .dropdown-menu li a', '.bootstrap-select.open .dropdown-menu li a',
    '.typeahead.dropdown-menu li a', '.typeahead.dropdown-menu .dropdown-item'];
  if (!items.length) for (const sel of known) {
    let found = [];
    try { found = Array.from(document.querySelectorAll(sel)); } catch (e) { continue; }
    items = judge(found);
    if (items.length) { source = 'library'; break; }
  }
  // 3. An open listbox next to the field.
  if (!items.length) for (const box of document.querySelectorAll('[role=listbox]')) {
    if (!q.visible(box) || !near(box)) continue;
    items = judge(optionsIn(box));
    if (items.length) { source = 'listbox'; break; }
  }
  // 4. A list that appeared next to the field since typing began.
  if (!items.length && watch) {
    const fresh = [];
    for (const n of [...watch.added, ...watch.changed]) {
      if (!n.isConnected || !q.visible(n) || n.contains(el) || !near(n) || noise(n) || n.closest('select, datalist')) continue;
      const tag = n.tagName.toLowerCase();
      const kids = Array.from(n.children).filter((k) => q.visible(k) && q.text(k, 40));
      const sameTag = kids.length >= 2 && kids.every((k) => k.tagName === kids[0].tagName);
      if (['ul', 'ol', 'menu'].includes(tag) || n.getAttribute('role') === 'listbox' || n.getAttribute('role') === 'menu' || sameTag) {
        fresh.push(...(sameTag || kids.length ? kids : []));
      } else if (['li', 'a', 'button'].includes(tag) || n.getAttribute('role') === 'option') {
        fresh.push(n);
      } else {
        // A box that holds a list (div > ul > li).
        const list = n.querySelector('ul, ol, [role=listbox]');
        if (list) fresh.push(...Array.from(list.children));
      }
    }
    // A link that leads to another page (a live site search) is not a suggestion to choose.
    const leaves = (n) => { const link = n.matches('a[href]') ? n : n.querySelector('a[href]');
      return !!link && !/^(#|javascript:)/i.test(link.getAttribute('href') || '#'); };
    items = judge([...new Set(fresh)].filter((n) => !leaves(n) && (!el.form || !n.closest('form') || n.closest('form') === el.form)));
    if (items.length) source = 'appeared';
  }
  items = items.slice(0, 20);
  items.forEach((it, i) => it.setAttribute('data-leanqa-s', String(i)));
  return { items: items.map((it, i) => ({ selector: '[data-leanqa-s="' + i + '"]', text: q.text(it, 60) })),
    empty: empty && !items.length, loading: busy && !items.length, min, source,
    expanded: el.getAttribute('aria-expanded') === 'true' };
}
"""

# What choosing a suggestion changes: the field's value, the hidden values next to it (an id), its open state.
FIELD_STATE = r"""
(el) => {
  const box = el.form || el.closest('[data-leanqa-form]') || (el.parentElement && el.parentElement.parentElement) || document.body;
  const hidden = Array.from(box.querySelectorAll('input[type=hidden], select')).map((h) => (h.name || h.id) + '=' + h.value).join('&');
  const wrap = el.closest('[class*=select], [class*=autocomplete], [class*=combobox], [role=combobox]');
  return [el.value, hidden, el.getAttribute('aria-expanded') || '', wrap && wrap !== el ? (wrap.innerText || '').slice(0, 200) : ''].join('|');
}
"""

# A hidden <select> chosen directly, when what the library draws cannot be used: the first real option, with the
# events the library listens to.
SET_SELECT = r"""
(s) => {
  const placeholder = /^\s*(--|—|-|\.\.\.|…|select|choose|pick|please|none|seleccion|wähle|choisir)/i;
  const options = [...s.options];
  let i = options.findIndex((o) => !o.disabled && o.value !== '' && !placeholder.test(o.text));
  if (i < 0) i = options.findIndex((o) => !o.disabled && o.value !== '');
  if (i < 0) return '';
  if (s.selectedIndex !== i) {
    s.selectedIndex = i;
    s.dispatchEvent(new Event('input', { bubbles: true }));
    s.dispatchEvent(new Event('change', { bubbles: true }));
  }
  return options[i].text.trim().slice(0, 60);
}
"""

# The real option a <select> holds now ('' when it shows its placeholder).
SELECT_CHOICE = r"""
(s) => {
  const placeholder = /^\s*(--|—|-|\.\.\.|…|select|choose|pick|please|none|seleccion|wähle|choisir)/i;
  const o = s.options[s.selectedIndex];
  return o && o.value !== '' && !placeholder.test(o.text) ? o.text.trim().slice(0, 60) : '';
}
"""

# An empty spot inside the field's form (or dialog) a person could click to close a suggestion list: not a control,
# not a label, not the list (marked by SUGGESTIONS), and never outside the box (that could close a dialog).
NEUTRAL_POINT = r"""
(el) => {
  const box = el.closest('form, [data-leanqa-form], [role=dialog], dialog, .modal') || document.body;
  const r = box.getBoundingClientRect();
  const lists = Array.from(document.querySelectorAll('[data-leanqa-s], [data-leanqa-m]')).map((i) => i.parentElement).filter(Boolean);
  const bad = (n) => !n || !box.contains(n) || n === el
    || n.closest('a, button, input, select, textarea, label, summary, iframe, [role=button], [role=option], [role=listbox], [role=combobox], [onclick], [tabindex], [contenteditable=true], [data-leanqa-s], .select2-container, [class*=suggest], [class*=autocomplete], [class*=dropdown]')
    || lists.some((l) => l === n || l.contains(n));
  const top = Math.max(r.top, 0) + 3, bottom = Math.min(r.bottom, innerHeight) - 3;
  const left = Math.max(r.left, 0) + 3, right = Math.min(r.right, innerWidth) - 3;
  for (let y = top; y < bottom; y += 10) {
    for (const x of [left, right, (left + right) / 2]) {
      if (!bad(document.elementFromPoint(x, y))) return { x, y };
    }
  }
  return null;
}
"""

# Closed shadow roots a failed lookup may have been aimed into: the host the selector starts at, when it has a
# closed root, and the other closed hosts on the page (LeanQA's own bar is left out).
CLOSED_ROOTS = r"""
(css) => {
  const q = window.__leanqa;
  if (!q || !q.closedHosts) return { first: '', hosts: [] };
  const hosts = q.closedHosts.filter((h) => h.isConnected && !h.closest('[data-leanqa-hud], leanqa-hud')
    && h.tagName.toLowerCase() !== 'leanqa-hud');
  let first = '';
  const lead = (css || '').trim().split(/\s*[\s>+~]\s*/)[0];
  if (lead) { try { const el = document.querySelector(lead); if (el && q.closed.has(el)) first = q.name(el); } catch (e) {} }
  return { first, hosts: hosts.slice(0, 3).map(q.name) };
}
"""

# A large panel or dialog on screen that shows only its header (a chat panel opened with an empty body), in the page
# or an open shadow root. {loading: true} while it says it is loading, {empty, heading} when empty, null otherwise.
# Only panels with a header of their own are judged: a plain backdrop or overlay is not a panel.
EMPTY_PANEL = r"""
() => {
  const q = window.__leanqa;
  if (!q) return null;
  const vw = innerWidth, vh = innerHeight;
  const HEAD = 'header, h1, h2, h3, [class*=header i], [class*=title i], [aria-label*=close i], [class*=close i], style, script';
  const sel = 'dialog[open], [role=dialog], [role=alertdialog], [aria-modal=true], [class*=panel i], [class*=drawer i], [class*=modal i], [class*=chat i]';
  let loading = false;
  for (const el of q.deepAll(sel)) {
    if (el.closest('[data-leanqa-hud]') || !q.visible(el) || q.hiddenTree(el)) continue;
    const r = el.getBoundingClientRect();
    if (r.width * r.height < vw * vh * 0.2) continue;
    const dialog = el.matches('dialog, [role=dialog], [role=alertdialog], [aria-modal=true]');
    if (!dialog && getComputedStyle(el).position !== 'fixed') continue;
    const head = el.querySelector('header, h1, h2, h3, [class*=header i]');
    if (!head) continue;
    const said = q.text(el, 200);
    if (el.getAttribute('aria-busy') === 'true' || /loading|please wait|connecting|one moment|\u2026\s*$|\.\.\.\s*$/i.test(said)
        || el.querySelector('[aria-busy=true], [role=progressbar], [class*=spinner i], [class*=loader i], [class*=loading i], [class*=typing i], [class*=skeleton i]')) {
      loading = true;
      continue;
    }
    const copy = el.cloneNode(true);
    copy.querySelectorAll(HEAD).forEach((n) => n.remove());
    const text = (copy.textContent || '').replace(/\s+/g, ' ').trim();
    const things = copy.querySelectorAll('img, svg, canvas, video, iframe, input, button, select, textarea, a[href], li, p, [role=button]').length;
    if (text || things) continue;
    return { empty: q.name(el) + (el.getRootNode() !== document ? ' inside ' + q.name(el.getRootNode().host) : ''),
             heading: q.text(head, 60) };
  }
  return loading ? { loading: true } : null;
}
"""


# The flicker check (checks: [flicker]): headings and status lines that go blank while a click's requests are in
# flight, then come back. FLICKER_START notes up to 40 of them with their text and samples each animation frame
# (and every 16 ms as a fallback); FLICKER_STOP returns, per element, its text before and after and the longest
# time it was blank (empty, hidden or out of the page). An element replaced by the app is followed by its path.
FLICKER_START = r"""
() => {
  const q = window.__leanqa;
  if (q.flicker) clearInterval(q.flicker.timer);
  const sel = 'h1, h2, h3, [role=heading], header, [role=status], [aria-live], [role=progressbar]';
  const text = (el) => (el && el.isConnected && q.shown(el)) ? (el.innerText || el.textContent || '').replace(/\s+/g, ' ').trim() : '';
  const cands = (q.deepAll(sel) || []).filter((el) => !el.closest('[data-leanqa-hud]'))
    .map((el) => ({ el, t: text(el) })).filter((c) => c.t && c.t.length <= 300);
  // The innermost ones: a <header> whose heading blanks while its menu stays is still caught by the heading.
  const found = cands.filter((c) => !cands.some((o) => o !== c && c.el.contains(o.el))).slice(0, 40)
    .map((c) => ({ el: c.el, path: q.path(c.el), before: c.t.slice(0, 160), blankFrom: 0, longest: 0 }));
  const now = () => performance.now();
  const sample = () => {
    const t0 = now();
    for (const f of found) {
      if (!f.el.isConnected && f.path) { try { f.el = document.querySelector(f.path) || f.el; } catch (e) {} }
      const blank = !text(f.el);
      if (blank && !f.blankFrom) f.blankFrom = t0;
      if (!blank && f.blankFrom) { f.longest = Math.max(f.longest, t0 - f.blankFrom); f.blankFrom = 0; }
    }
  };
  const state = { found, timer: setInterval(sample, 16), on: true };
  const frame = () => { if (!state.on) return; sample(); requestAnimationFrame(frame); };
  requestAnimationFrame(frame);
  q.flicker = state;
  return found.length;
}
"""
FLICKER_STOP = r"""
() => {
  const q = window.__leanqa;
  const state = q.flicker;
  if (!state) return [];
  state.on = false;
  clearInterval(state.timer);
  q.flicker = null;
  const text = (el) => (el && el.isConnected && q.shown(el)) ? (el.innerText || el.textContent || '').replace(/\s+/g, ' ').trim() : '';
  return state.found.map((f) => ({ path: f.path, before: f.before, after: text(f.el).slice(0, 160),
    blank_ms: Math.round(f.blankFrom ? Math.max(f.longest, performance.now() - f.blankFrom) : f.longest),
    still_blank: !!f.blankFrom }));
}
"""
