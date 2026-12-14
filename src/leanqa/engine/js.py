"""JavaScript that runs inside the tested page. Kept in one place so it is easy to review."""

# Installed with add_init_script, so it exists in every document before page code runs.
HELPERS = r"""
(() => {
  if (window.__leanqa) return;
  const q = {};
  q.xss = 0;
  q.visible = (el) => {
    if (!el || !el.getBoundingClientRect) return false;
    const r = el.getBoundingClientRect();
    if (r.width < 1 || r.height < 1) return false;
    const s = getComputedStyle(el);
    return s.visibility !== 'hidden' && s.display !== 'none' && parseFloat(s.opacity || '1') > 0.01;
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
  const sel = 'a,button,input,select,textarea,summary,label,[role],[onclick],[data-testid],[data-test],h1,h2,h3,img[alt]';
  const out = [];
  let i = 0;
  for (const el of document.querySelectorAll(sel)) {
    if (!q.visible(el)) continue;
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
      testid: el.getAttribute('data-testid') || el.getAttribute('data-test') || '',
      title: el.getAttribute('title') || '',
      alt: el.getAttribute('alt') || '',
    });
    if (out.length >= 400) break;
  }
  return out;
}
"""

PERF = r"""
() => new Promise((resolve) => {
  const q = window.__leanqa || {};
  setTimeout(() => {
    const nav = performance.getEntriesByType('navigation')[0] || {};
    const res = performance.getEntriesByType('resource');
    let bytes = nav.transferSize || 0;
    const heavy = [];
    for (const r of res) {
      bytes += r.transferSize || 0;
      if ((r.transferSize || 0) > 300 * 1024) heavy.push({ url: r.name, kb: Math.round(r.transferSize / 1024) });
    }
    heavy.sort((a, b) => b.kb - a.kb);
    resolve({
      ttfb: Math.round(nav.responseStart || 0),
      dom_content_loaded: Math.round(nav.domContentLoadedEventEnd || 0),
      load: Math.round(nav.loadEventEnd || 0),
      lcp: Math.round(q.lcp || 0),
      cls: Math.round((q.cls || 0) * 1000) / 1000,
      requests: res.length + 1,
      transfer_kb: Math.round(bytes / 1024),
      dom_nodes: document.getElementsByTagName('*').length,
      heavy: heavy.slice(0, 5),
    });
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
  for (const img of document.images) {
    const src = img.currentSrc || img.src || '';
    if (!src) continue;
    const r = img.getBoundingClientRect();
    const shown = q.visible(img);
    const item = { src, selector: q.path(img), alt: img.getAttribute('alt'), w: Math.round(r.width), h: Math.round(r.height),
      nw: img.naturalWidth, nh: img.naturalHeight, complete: img.complete, visible: shown,
      fit: getComputedStyle(img).objectFit, svg: /\.svg(\?|$)/i.test(src) || src.startsWith('data:image/svg') };
    out.push(item);
    if (out.length >= 150) break;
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

FORMS = r"""
(opts) => {
  const q = window.__leanqa;
  opts = opts || {};
  const scope = opts.root ? document.querySelector(opts.root) : document;
  if (!scope) return [];
  const body = document.body;
  const danger = /delete|remove|destroy|pay\b|purchase|checkout|place order|unsubscribe|deactivate|cancel account|send (code|sms|otp)|get code|resend|حذف|پرداخت|دریافت کد|ارسال کد|ارسال مجدد|supprimer|eliminar|löschen/i;
  const submitWord = /submit|send|save|ok\b|apply|add|create|update|confirm|continue|next|search|register|sign ?up|ثبت|ذخیره|ارسال|تایید|تأیید|اعمال|افزودن|ایجاد|ادامه|بعدی|جستجو|ویرایش/i;
  const skipWord = /cancel|close|back|dismiss|reset|clear|انصراف|بستن|بازگشت|لغو|پاک/i;
  const field = (el) => {
    const tag = el.tagName.toLowerCase();
    if (!['input', 'textarea', 'select'].includes(tag)) return null;
    const type = (el.getAttribute('type') || (tag === 'input' ? 'text' : tag)).toLowerCase();
    if (['hidden', 'submit', 'button', 'reset', 'image', 'file'].includes(type)) return null;
    if (el.disabled || el.readOnly || !q.visible(el)) return null;
    const label = el.labels && el.labels.length ? q.text(el.labels[0], 60) : (el.getAttribute('aria-label') || '');
    const num = (name) => { const v = el.getAttribute(name); return v === null || v === '' ? null : v; };
    return { selector: q.path(el), tag, type, name: el.getAttribute('name') || '',
      required: !!el.required || el.getAttribute('aria-required') === 'true',
      label, placeholder: el.getAttribute('placeholder') || '', options: tag === 'select' ? el.options.length : 0,
      min: num('min'), max: num('max'), minlength: num('minlength'), maxlength: num('maxlength'),
      pattern: num('pattern'), step: num('step'), inputmode: el.getAttribute('inputmode') || '',
      autocomplete: el.getAttribute('autocomplete') || '' };
  };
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
      novalidate: isForm ? box.noValidate : true });
  }
  return out;
}
"""

# Everything a sign-in screen is made of, with or without a <form> element (single-page apps often have none).
LOGIN_PROBE = r"""
() => {
  const q = window.__leanqa;
  const words = (el) => [el.getAttribute('name'), el.id, el.getAttribute('placeholder'), el.getAttribute('aria-label'),
    el.getAttribute('autocomplete'), el.labels && el.labels.length ? q.text(el.labels[0], 60) : ''].join(' ').toLowerCase();
  const otpWord = /otp|one[-_ ]?time|verif|\bcode\b|\bpin\b|token|کد ?(تایید|تأیید|فعال ?سازی|ورود|یک ?بار|ارسال ?شده|پیامک)|رمز ?(یک ?بار|پویا)/i;
  // Codes that are data, not a sign-in step: a postal code, a national id, a discount.
  const notOtp = /postal|zip|post ?code|country|area|national|discount|کد ?پستی|کد ?ملی|کد ?تخفیف|کد ?کشور|پیش ?شماره/i;
  const extraWord = /invit|referr|promo|coupon|voucher|دعوت|معرف|تخفیف/i;
  // Inputs are often transparent overlays on top of custom boxes (one-time codes): opacity does not hide them.
  const shown = (el) => {
    const r = el.getBoundingClientRect();
    if (r.width < 1 || r.height < 1) return false;
    const s = getComputedStyle(el);
    return s.visibility !== 'hidden' && s.display !== 'none';
  };
  const idWord = /user|e-?mail|login|phone|mobile|\btel\b|cell|msisdn|account|شماره|موبایل|تلفن|همراه|ایمیل|نام کاربری|کاربر/i;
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
        || (/کد|رمز|code/i.test(hint) && !notOtp.test(hint) && !idWord.test(hint) && max >= 4 && max <= 8
            && /numeric|tel|number/.test(el.getAttribute('inputmode') || type))) kind = 'otp';
    else if (['email', 'tel'].includes(type) || /username|email|tel/.test(auto) || idWord.test(hint)) kind = 'identifier';
    else if (type === 'search' || el.tagName === 'TEXTAREA') { other++; continue; }
    else if (/name|first|last|address|city|زبان|نام خانوادگی/.test(hint)) { other++; continue; }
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
  const submitWord = /log ?in|sign ?in|continue|next|submit|send|verify|confirm|get code|enter|ورود|ادامه|ارسال|تایید|تأیید|بعدی|دریافت کد|وارد/i;
  const skipWord = /google|apple|facebook|github|microsoft|twitter|forgot|فراموش|register|sign ?up|ثبت ?نام|create account|resend|send again|again|back|cancel|change|مجدد|دوباره|بازگشت|ویرایش|تغییر|انصراف/i;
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

# Dialogs, sheets and banners that sit on top of the page (install prompts, cookie banners, promotions, ...).
OVERLAY_PROBE = r"""
() => {
  const q = window.__leanqa;
  const vw = window.innerWidth, vh = window.innerHeight;
  const seen = new Set();
  const out = [];
  const area = (r) => Math.max(0, Math.min(r.right, vw) - Math.max(r.left, 0)) * Math.max(0, Math.min(r.bottom, vh) - Math.max(r.top, 0));
  const consider = (el, how) => {
    if (!el || seen.has(el) || !q.visible(el)) return;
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
  const danger = /delete|remove|destroy|erase|\bpay\b|payment|purchase|\bbuy\b|checkout|place order|order now|unsubscribe|subscribe|install|log ?out|sign ?out|deactivate|cancel (account|subscription|order)|send (code|sms|otp)|resend|get code|حذف|پاک ?کردن|پرداخت|خرید|نصب|عضویت|خروج|لغو اشتراک|ارسال (مجدد|کد)|دریافت کد|غیر ?فعال ?سازی|supprimer|eliminar|löschen/i;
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

# What lies on top of a control at its centre, when Playwright says something intercepts its clicks.
COVERER = r"""
(sel) => {
  const el = document.querySelector(sel);
  if (!el) return null;
  const r = el.getBoundingClientRect();
  const top = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2);
  if (!top) return { offscreen: true };
  const box = top.getBoundingClientRect();
  const cls = typeof top.className === 'string' ? top.className.trim().split(/\s+/).slice(0, 3).join('.') : '';
  return { tag: top.tagName.toLowerCase(), id: top.id || '', cls, w: Math.round(box.width), h: Math.round(box.height),
           hud: !!top.closest('[data-leanqa-hud], leanqa-hud') || top.tagName.toLowerCase() === 'leanqa-hud',
           inside: el.contains(top) || top.contains(el) };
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

# Buttons and links that are clearly for developers: "[DEV] ...", "debug", "skip login", "بدون لاگین"...
DEBUG_CONTROLS = r"""
() => {
  const q = window.__leanqa;
  const words = /^\s*\[(dev|debug|test|qa)\]|^\s*(qa|dev|debug)\b|\b(debug|dev only|test only|bypass|skip (login|sign[- ]?in|auth))\b|without (login|sign[- ]?in)|(بدون|بی) ?(لاگین|ورود)|حالت توسعه|دیباگ/i;
  const out = [];
  const seen = new Set();
  // Text that comes from data (a visitor called "QA Free Test" in a list of conversations) is not a control's name.
  const dataRow = (el) => el.closest('td, th, tr, tbody, [role=row], [role=gridcell], [role=cell], [role=listitem], [role=option], [role=treeitem]')
    || (el.closest('li') && el.closest('li').parentElement && el.closest('li').parentElement.children.length > 3
        && !el.closest('nav, header, [role=menu], [role=menubar], [role=toolbar]'));
  for (const el of document.querySelectorAll('button, a[href], [role=button]')) {
    if (!q.visible(el) || el.closest('[data-leanqa-hud]') || dataRow(el)) continue;
    const text = (q.text(el, 80) || el.getAttribute('aria-label') || '').trim();
    const match = text && text.match(words);
    if (!match || seen.has(text)) continue;
    seen.add(text);
    // Where it is, so it can be judged without the screenshot: the element, its id/classes/link, its section.
    const tag = el.tagName.toLowerCase();
    const id = el.id ? '#' + el.id : '';
    const cls = (el.getAttribute('class') || '').trim().split(/\s+/).filter(Boolean).slice(0, 3).map((c) => '.' + c).join('');
    const href = tag === 'a' ? el.getAttribute('href') || '' : '';
    const section = el.closest('section, form, nav, header, footer, [role=dialog], [id]');
    const heading = section && section !== el ? (section.querySelector('h1, h2, h3, legend')?.textContent || '').trim().slice(0, 60) : '';
    out.push({ text, match: match[0].trim(), element: `<${tag}${id}${cls}>`, href, section: heading,
               selector: q.path ? q.path(el) : '' });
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

# A box's clock: time readouts (0:12, ۰:۱۲) and progress values, to see whether something is playing.
BOX_CLOCK = r"""
(root) => {
  const box = root ? document.querySelector(root) : document.body;
  if (!box) return null;
  const digits = (s) => s.replace(/[۰-۹]/g, (d) => '۰۱۲۳۴۵۶۷۸۹'.indexOf(d)).replace(/[٠-٩]/g, (d) => '٠١٢٣٤٥٦٧٨٩'.indexOf(d));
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
  const closeWord = /close|dismiss|cancel|بستن|انصراف|×|✕|✖/i;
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
  const words = /success|saved|thank|sent|created|updated|done|موفق|ثبت شد|ذخیره شد|ارسال شد|انجام شد|با تشکر/i;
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
    if (!q.visible(b) || b.closest('[data-leanqa-hud]')) continue;
    const s = getComputedStyle(b);
    const off = b.disabled || b.getAttribute('aria-disabled') === 'true' || s.cursor === 'not-allowed' || s.pointerEvents === 'none';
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
  const out = { reason: '', save: /\b(save|update|apply|publish|submit|store|confirm)\b|ذخیره|ثبت|اعمال/i.test(label),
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
  const closeWord = /^(×|✕|✖|x)$|close|dismiss|cancel|back|بستن|انصراف|بازگشت|لغو|برگشت/i;
  const danger = /delete|remove|destroy|\bpay\b|purchase|\bbuy\b|log ?out|sign ?out|unsubscribe|حذف|پرداخت|خرید|خروج|لغو اشتراک/i;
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
  const closeWord = /^(×|✕|✖|x)$|close|dismiss|cancel|back|later|بستن|انصراف|بازگشت|لغو|برگشت|بعدا/i;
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
