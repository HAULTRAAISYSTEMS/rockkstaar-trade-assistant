/* Tap-to-inspect: any element with data-inspect='{"title","formula","inputs":[],"source","limits"}'
   opens one accessible dialog showing how the number was made. Works for
   content loaded later (event delegation). */
(function () {
  'use strict';
  if (window.__tsInspect) return;
  window.__tsInspect = true;
  var dlg = null, lastFocus = null;
  function el(tag, cls, text) { var n = document.createElement(tag); if (cls) n.className = cls; if (text != null) n.textContent = text; return n; }
  function ensure() {
    if (dlg) return dlg;
    dlg = document.createElement('dialog');
    dlg.className = 'ins';
    dlg.setAttribute('aria-labelledby', 'ins-title');
    dlg.addEventListener('click', function (e) { if (e.target === dlg) close(); });
    dlg.addEventListener('close', function () { if (lastFocus && lastFocus.focus) lastFocus.focus(); });
    document.body.appendChild(dlg);
    return dlg;
  }
  function close() { if (dlg && dlg.open) dlg.close(); }
  function row(label, value) {
    if (!value || (Array.isArray(value) && !value.length)) return null;
    var d = el('div', 'ins-row');
    d.appendChild(el('dt', null, label));
    var dd = el('dd');
    if (Array.isArray(value)) { var ul = el('ul'); value.forEach(function (v) { ul.appendChild(el('li', null, v)); }); dd.appendChild(ul); }
    else dd.textContent = value;
    d.appendChild(dd);
    return d;
  }
  function open(data, from) {
    var d = ensure();
    lastFocus = from;
    d.textContent = '';
    var h = el('h3', 'ins-title', data.title || 'How this number is made'); h.id = 'ins-title';
    d.appendChild(h);
    var dl = el('dl', 'ins-list');
    [['Formula', data.formula], ['Inputs', data.inputs], ['Source', data.source], ['Filing / as of', data.date],
     ['Assumptions', data.assumptions], ['Limitations', data.limits]].forEach(function (p) {
      var r = row(p[0], p[1]); if (r) dl.appendChild(r);
    });
    d.appendChild(dl);
    var b = el('button', 'ins-close', 'Close'); b.type = 'button';
    b.addEventListener('click', close);
    d.appendChild(b);
    if (d.showModal) d.showModal(); else d.setAttribute('open', '');
    b.focus();
  }
  document.addEventListener('click', function (e) {
    var t = e.target.closest ? e.target.closest('[data-inspect]') : null;
    if (!t) return;
    var raw = t.getAttribute('data-inspect');
    try { open(JSON.parse(raw), t); e.preventDefault(); } catch (err) { /* malformed: ignore */ }
  });
})();
