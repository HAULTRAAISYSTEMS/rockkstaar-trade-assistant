/* Command Center: the sections added inside existing cards.

   AI Market Briefing  → "Where money moved today" (one-line leader and laggard from /api/today/breadth;
                          the sector tiles themselves are in the Market panel, never shown twice)
                         "Your holdings vs their sector" (money strip moves + sector fund
                          + M.C.F.F. status)
   Economy & Markets   → "What the data moves" (10Y, dollar, oil, gold, bitcoin with a
                          month of closes, /api/command/macro)
                         "Biggest movers on your watchlists" (/api/command/movers)
   Everything is real data; a section with nothing to show says so. */
(function () {
  'use strict';
  var $ = function (id) { return document.getElementById(id); };
  if (!$('cb-heat') && !$('cb-macro')) return;
  var esc = function (s) { return String(s == null ? '' : s).replace(/[&<>"']/g, function (c) { return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]; }); };
  var get = function (u) { return fetch(u, { credentials: 'same-origin', cache: 'no-store' }).then(function (r) { return r.ok ? r.json() : null; }).catch(function () { return null; }); };
  var pct = function (v, d) { return v == null || isNaN(v) ? '—' : (v > 0 ? '+' : v < 0 ? '−' : '') + Math.abs(v).toFixed(d == null ? 2 : d) + '%'; };
  var tone = function (v) { return v > 0.05 ? 'is-up' : v < -0.05 ? 'is-down' : 'is-flat'; };
  var sectors = {};          // ETF → change %, from the heatmap
  var lastHold = null;

  // ── Sector heatmap ───────────────────────────────────────────────────
  function heat() {
    get('/api/today/breadth').then(function (d) {
      var box = $('cb-heat'); if (!box) return;
      var rows = (d && d.rows || []).filter(function (r) { return r.change_pct != null; });
      if (!rows.length) { box.innerHTML = '<span class="cc-empty">Sector quotes unavailable right now.</span>'; return; }
      sectors = {};
      rows.forEach(function (r) { sectors[r.symbol] = r.change_pct; });
      // The tiles themselves live in the Market panel (one copy of each sector). Here: only who led and who lagged.
      var lead = rows[0], lag = rows[rows.length - 1];
      box.innerHTML = '<span class="cb-lead ' + tone(lead.change_pct) + '"><b>' + esc(lead.symbol) + '</b> ' + pct(lead.change_pct) + ' <i>leads</i></span>' +
        '<span class="cb-lag ' + tone(lag.change_pct) + '"><b>' + esc(lag.symbol) + '</b> ' + pct(lag.change_pct) + ' <i>lags</i></span>' +
        '<button type="button" class="cb-go" data-cb-go>See every sector ↓</button>';
      var go = box.querySelector('[data-cb-go]');
      if (go) go.addEventListener('click', function () {
        var m = document.querySelector('#cmd27-mode [data-mode="market"]');
        if (m && m.getAttribute('aria-pressed') !== 'true') m.click();       // the panel is only open in Market mode
        var panel = $('globe-intelligence');
        if (panel) setTimeout(function () { panel.scrollIntoView({ behavior: 'smooth', block: 'start' }); }, 60);
      });
      var note = $('cb-heat-note');
      if (note && d) note.textContent = d.advancing + ' of ' + d.total + ' up';
      if (lastHold) holdings(lastHold);
    });
  }

  // ── Holdings vs their sector ─────────────────────────────────────────
  var sectorOf = {}, statusOf = {};
  function holdings(moves) {
    lastHold = moves;
    var wrap = $('cb-hold-wrap'), ul = $('cb-hold'); if (!wrap || !ul) return;
    if (!moves || !moves.length) { wrap.hidden = true; return; }
    wrap.hidden = false;
    var need = moves.map(function (m) { return m.ticker; }).filter(function (t) { return !(t in sectorOf); });
    if (need.length) {
      need.forEach(function (t) { sectorOf[t] = null; });
      get('/api/command/holding-sectors?tickers=' + encodeURIComponent(need.join(','))).then(function (d) {
        Object.keys((d && d.sectors) || {}).forEach(function (t) { sectorOf[t] = d.sectors[t]; });
        holdings(lastHold);
      });
      get('/api/wealth/mcff-status?only=1&tickers=' + encodeURIComponent(need.join(','))).then(function (d) {
        ((d && (d.statuses || d.rows)) || []).forEach(function (r) { if (r && r.ticker && r.researched) statusOf[r.ticker] = r.status; });
        holdings(lastHold);
      });
    }
    ul.innerHTML = moves.slice().sort(function (a, b) { return Math.abs(b.dollars || 0) - Math.abs(a.dollars || 0); }).slice(0, 6).map(function (m) {
      var s = sectorOf[m.ticker], spct = s && s.etf ? sectors[s.etf] : null;
      var vs = '', chip = '';
      if (spct != null && m.pct != null) {
        var gap = m.pct - spct;
        chip = gap > 0.5 ? '<i class="cb-chip is-up">beat</i>' : gap < -0.5 ? '<i class="cb-chip is-down">lagged</i>' : '<i class="cb-chip is-flat">in line</i>';
        vs = '<span class="cb-vs">' + esc(s.etf) + ' ' + pct(spct, 1) + '</span>';
      } else {
        vs = '<span class="cb-vs muted">sector n/a</span>';
      }
      var st = statusOf[m.ticker], stc = !st ? '' : /DO NOT|AVOID/i.test(st) ? 'is-down' : /BUY/i.test(st) ? 'is-up' : 'is-flat';
      return '<li><a href="/stock/' + encodeURIComponent(m.ticker) + '"><b>' + esc(m.ticker) + '</b><em class="' + tone(m.pct) + '">' + pct(m.pct) + '</em>' +
        vs + chip + (st ? '<i class="cb-mcff ' + stc + '" title="M.C.F.F. status">' + esc(st) + '</i>' : '') + '</a></li>';
    }).join('');
  }
  document.addEventListener('cmd27:portfolio-summary', function (e) { holdings((e.detail && e.detail.moves) || []); });

  // ── Macro board ──────────────────────────────────────────────────────
  // Rising rates, dollar or oil are headwinds for stocks: their "up" is red.
  var HEADWIND = { '^TNX': 1, 'DX-Y.NYB': 1, 'CL=F': 1 };
  var WHY = { '^TNX': 'Higher yields make stocks, especially growth, worth less today.',
    'DX-Y.NYB': 'A stronger dollar cuts the value of US companies\' foreign sales.',
    'CL=F': 'Higher oil raises costs and inflation.',
    'GC=F': 'Gold rises when investors want safety or expect inflation.',
    'BTC-USD': 'Bitcoin often moves with risk appetite.' };
  function spark(v, up) {
    if (!v || v.length < 2) return '';
    var lo = Math.min.apply(null, v), hi = Math.max.apply(null, v), w = 90, h = 26;
    var pts = v.map(function (x, i) { return (i / (v.length - 1) * w).toFixed(1) + ',' + (h - (hi === lo ? h / 2 : (x - lo) / (hi - lo) * h)).toFixed(1); }).join(' ');
    return '<svg class="cb-spark ' + up + '" viewBox="0 0 ' + w + ' ' + h + '" preserveAspectRatio="none" aria-hidden="true"><polyline points="' + pts + '"/></svg>';
  }
  function fmt(r) {
    if (r.kind === 'yield') return r.price.toFixed(2) + '%';
    if (r.kind === 'index') return r.price.toFixed(1);
    return '$' + (r.price >= 10000 ? (r.price / 1000).toFixed(1) + 'K' : r.price.toLocaleString('en-US', { maximumFractionDigits: r.price < 100 ? 2 : 0 }));
  }
  function macro() {
    get('/api/command/macro').then(function (d) {
      var box = $('cb-macro'); if (!box) return;
      var rows = (d && d.rows) || [];
      if (!rows.some(function (r) { return r.price != null; })) { box.innerHTML = '<span class="cc-empty">Rates, dollar, oil, gold and bitcoin are unavailable right now.</span>'; return; }
      box.innerHTML = rows.map(function (r) {
        if (r.price == null) return '<div class="cb-m is-na"><small>' + esc(r.label) + '</small><b>—</b></div>';
        var move = r.kind === 'yield' ? (r.chg_5d >= 0 ? '+' : '−') + Math.abs(r.chg_5d * 100).toFixed(0) + 'bp' : pct(r.pct_5d, 1);
        var good = HEADWIND[r.symbol] ? -r.pct_5d : r.pct_5d;
        var t = Math.abs(r.pct_5d) < 0.1 ? 'is-flat' : good > 0 ? 'is-up' : 'is-down';
        return '<div class="cb-m" title="' + esc(WHY[r.symbol] || '') + '"><small>' + esc(r.label) + '</small><b>' + fmt(r) + '</b>' +
          spark(r.spark, t) + '<em class="' + t + '">' + (r.pct_5d >= 0 ? '↗ ' : '↘ ') + move + ' 5d</em></div>';
      }).join('');
    });
  }

  // ── Watchlist movers ─────────────────────────────────────────────────
  function movers() {
    get('/api/command/movers').then(function (d) {
      var box = $('cb-movers'); if (!box) return;
      if (!d || !d.ok) { box.innerHTML = '<span class="cc-empty">' + (d && d.tracked ? 'Waiting for quotes on your watchlists.' : 'Add tickers to a watchlist to see movers here.') + '</span>'; return; }
      var col = function (rows, title, cls) {
        return '<div class="cb-mv"><h4 class="' + cls + '">' + title + '</h4>' + (rows.length ? rows.map(function (r) {
          return '<a href="/stock/' + encodeURIComponent(r.ticker) + '"><b>' + esc(r.ticker) + '</b><em class="' + tone(r.change_pct) + '">' + pct(r.change_pct) + '</em></a>';
        }).join('') : '<span class="muted">None today</span>') + '</div>';
      };
      box.innerHTML = col(d.up, 'Up most', 'is-up') + col(d.down, 'Down most', 'is-down');
      var n = $('cb-movers-note'); if (n) n.textContent = d.count + ' tickers';
    });
  }

  function all() { if (document.hidden) return; heat(); macro(); movers(); }
  all();
  setInterval(all, 60000);
  document.addEventListener('visibilitychange', function () { if (!document.hidden) all(); });
})();
