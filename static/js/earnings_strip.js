/* After EPS is published, display the tape's labeled session move. */
(function () {
  'use strict';
  var strip = document.getElementById('earn-strip');
  if (!strip) return;
  var phone = document.getElementById('earn-strip-phone');
  var desktop = document.getElementById('earn-strip-desktop');
  var narrow = matchMedia('(max-width: 760px)');
  function placeStrip() {
    var slot = narrow.matches ? phone : desktop;
    if (slot && slot.nextElementSibling !== strip) slot.after(strip);
  }
  narrow.addEventListener('change', placeStrip);
  placeStrip();
  function render(items) {
    if (!Array.isArray(items) || !items.length) return;
    var L = { pre: 'PRE ', post: 'AH ', overnight: '24H ' };
    var by = {};
    items.forEach(function (i) { if (i && i.symbol) by[String(i.symbol).toUpperCase()] = i; });
    strip.querySelectorAll('.es-item').forEach(function (a) {
      if (!a.classList.contains('is-reported')) return;
      var it = by[a.getAttribute('data-es')], el = a.querySelector('[data-es-move]');
      if (!it || !el) return;
      var ext = L[it.ext] && it.ext_pct != null && it.ext_pct !== '' && Number.isFinite(Number(it.ext_pct));
      var p = { pct: ext ? Number(it.ext_pct) : (it.change_pct != null && it.change_pct !== '' && Number.isFinite(Number(it.change_pct)) ? Number(it.change_pct) : null),
                label: ext ? L[it.ext] : '' };
      if (p.pct == null) { el.hidden = true; return; }
      var txt = (p.label || 'Session ') + (p.pct >= 0 ? '+' : '') + p.pct.toFixed(2) + '%';
      if (el.textContent !== txt) el.textContent = txt;
      el.hidden = false;
      el.classList.toggle('is-up', p.pct > 0); el.classList.toggle('is-down', p.pct < 0);
    });
  }
  document.addEventListener('tradestaar:tape', function (e) { render(e.detail); });
})();
