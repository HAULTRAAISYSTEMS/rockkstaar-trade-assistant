/* Setup cards on the Command Center, live.

   Each card's plan (stop, entry zone, T1, T2) sits on a ladder with the live
   price as a dot (from the shared tape), and the card says where the price
   stands against the plan:
     In zone · Above zone (wait for a pullback) · Below zone · Hit T1 ·
     Hit T2 · Stopped
   The decision (ENTER / WAIT / AVOID, from the scanner) is held to the Game
   Plan's market gate: CAUTION needs 22+/30, RISK-OFF 27+/30. A setup under
   the bar is marked Gated (violet edge and badge); ENTER becomes WAIT. */
(function () {
  'use strict';
  var cards = [].slice.call(document.querySelectorAll('[data-sx]'));
  if (!cards.length) return;
  var BAR = { 'CAUTION': 22, 'RISK-OFF': 27 };
  var verdict = null;

  function n(v) { var x = parseFloat(v); return isFinite(x) ? x : null; }
  function set(el, t) { if (el && el.textContent !== t) el.textContent = t; }

  function where(c, px) {
    var d = c.dir;
    function past(a, b) { return d > 0 ? a >= b : a <= b; }
    if (c.stop != null && (d > 0 ? px <= c.stop : px >= c.stop)) return ['Stopped', 'stop'];
    if (c.t2 != null && past(px, c.t2)) return ['Hit T2', 'win'];
    if (c.t1 != null && past(px, c.t1)) return ['Hit T1', 'win'];
    if (px >= c.lo && px <= c.hi) return ['In zone', 'zone'];
    if (d > 0 ? px > c.hi : px < c.lo) return [d > 0 ? 'Above zone · wait for a pullback' : 'Below zone · wait for a bounce', 'chase'];
    return [d > 0 ? 'Below zone' : 'Above zone', 'below'];
  }

  function paint(card, px) {
    var c = {
      dir: n(card.getAttribute('data-dir')) || 1, lo: n(card.getAttribute('data-lo')), hi: n(card.getAttribute('data-hi')),
      stop: n(card.getAttribute('data-stop')), t1: n(card.getAttribute('data-t1')), t2: n(card.getAttribute('data-t2'))
    };
    if (px != null) set(card.querySelector('[data-sx-px]'), px.toFixed(2));
    if (c.lo == null || c.stop == null || c.t1 == null || px == null) return;
    var pts = [c.stop, c.lo, c.hi, c.t1, px].concat(c.t2 != null ? [c.t2] : []);
    var lo = Math.min.apply(null, pts), hi = Math.max.apply(null, pts), pad = (hi - lo) * 0.06 || 1;
    lo -= pad; hi += pad;
    function pos(v) { return ((v - lo) / (hi - lo) * 100).toFixed(2) + '%'; }
    var z = card.querySelector('[data-sx-zone]');
    if (z) { z.style.left = pos(Math.min(c.lo, c.hi)); z.style.width = (Math.abs(c.hi - c.lo) / (hi - lo) * 100).toFixed(2) + '%'; }
    [['stop', c.stop], ['t1', c.t1], ['t2', c.t2]].forEach(function (m) {
      var el = card.querySelector('[data-sx-mk="' + m[0] + '"]'); if (el && m[1] != null) el.style.left = pos(m[1]);
    });
    var dot = card.querySelector('[data-sx-dot]'); if (dot) dot.style.left = pos(px);
    var w = where(c, px);
    set(card.querySelector('[data-sx-live]'), w[0]);
    card.setAttribute('data-where', w[1]);
  }

  function gate() {
    var bar = BAR[verdict] || 0, gated = 0;
    cards.forEach(function (card) {
      var total = n(card.getAttribute('data-total')), base = card.getAttribute('data-base') || 'WAIT';
      var under = bar && (total == null || total < bar);
      var dec = base === 'ENTER' && under ? 'WAIT' : base;
      card.classList.toggle('is-gated', !!under);
      if (under) card.title = 'Gated: scores ' + (total == null ? '?' : total) + '/30, this market needs ' + bar + '+. ' + (card.getAttribute('data-reason') || '');
      card.classList.remove('is-enter', 'is-wait', 'is-avoid'); card.classList.add('is-' + dec.toLowerCase());
      set(card.querySelector('[data-sx-dec]'), under ? 'GATED' : dec);
      if (under) gated++;
    });
    var g = document.getElementById('sx-gate');
    if (g) {
      g.hidden = !bar;
      if (bar) g.textContent = (verdict === 'RISK-OFF' ? 'Risk-Off' : 'Caution') + ' market: only setups scoring ' + bar + '+/30 qualify' +
        (gated ? ' · ' + gated + ' gated' : '') + '.';
      g.className = 'sx-gate is-' + String(verdict || '').toLowerCase();
    }
  }

  // Score tier colours the 30-point chip: 24+ high, 15-23 medium, under 15 low.
  cards.forEach(function (card) {
    var t = n(card.getAttribute('data-total'));
    card.setAttribute('data-tier', t == null ? '' : t >= 24 ? 'high' : t >= 15 ? 'mid' : 'low');
    paint(card, n(card.getAttribute('data-px')));
  });
  document.addEventListener('tradestaar:tape', function (e) {
    var items = Array.isArray(e.detail) ? e.detail : [];
    var by = {}; items.forEach(function (i) { if (i && i.symbol) by[String(i.symbol).toUpperCase()] = i; });
    cards.forEach(function (card) {
      var it = by[card.getAttribute('data-sym')]; if (!it) return;
      var px = n(it.price); if (px != null) paint(card, px);
    });
  });
  function onPlan(d) { if (d && d.ok) { verdict = d.verdict; gate(); } }
  document.addEventListener('cmd27:gameplan', function (e) { onPlan(e.detail); });
  onPlan(window.__cmd27Gameplan);
})();
