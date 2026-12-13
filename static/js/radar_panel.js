/* Radar side panel: 1-minute chart (VWAP, EMA 9, EMA 20), Level 2 and Time &
   Sales (the Terminal's depth panel, one symbol at a time on the shared Schwab
   streamer), catalyst and SEC offering filings. Arrow keys step through the
   scanner rows; Esc closes. */
(function () {
  'use strict';
  var panel = document.getElementById('rp');
  if (!panel) return;
  // The page wrapper is its own stacking layer under the app's top bar and
  // phone tab bar; living on <body> lets the panel sit above both.
  if (panel.parentNode !== document.body) document.body.appendChild(panel);
  var $ = function (id) { return document.getElementById(id); };
  var sym = '', chart = null, series = {}, chartTimer = null, lastFocus = null, reqId = 0;
  var ET = 'America/New_York';

  function el(tag, cls, text) {
    var n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text !== undefined && text !== null) n.textContent = text;
    return n;
  }
  function money(v) { return v == null ? '—' : '$' + Number(v).toFixed(v < 1 ? 4 : 2); }
  function ago(iso) {
    var t = Date.parse(iso); if (!t) return '';
    var m = Math.max(0, Math.round((Date.now() - t) / 60000));
    return m < 60 ? m + 'm ago' : m < 1440 ? Math.round(m / 60) + 'h ago' : Math.round(m / 1440) + 'd ago';
  }

  // ── chart ───────────────────────────────────────────────────────────────
  function ensureChart() {
    if (chart || !window.LightweightCharts) return !!chart;
    var css = getComputedStyle(document.documentElement);
    chart = LightweightCharts.createChart($('rp-chart'), {
      autoSize: true,
      layout: {background: {color: 'transparent'}, textColor: '#8d9bb0', fontFamily: 'IBM Plex Mono, monospace'},
      grid: {vertLines: {color: 'rgba(255,255,255,.04)'}, horzLines: {color: 'rgba(255,255,255,.04)'}},
      rightPriceScale: {borderColor: 'rgba(53,224,255,.2)'},
      timeScale: {borderColor: 'rgba(53,224,255,.2)', timeVisible: true, secondsVisible: false,
        tickMarkFormatter: function (t) { return new Date(t * 1000).toLocaleTimeString('en-US', {timeZone: ET, hour: 'numeric', minute: '2-digit'}); }},
      localization: {timeFormatter: function (t) { return new Date(t * 1000).toLocaleString('en-US', {timeZone: ET, hour: 'numeric', minute: '2-digit', month: 'short', day: 'numeric'}) + ' ET'; }},
      crosshair: {mode: 0}
    });
    series.candle = chart.addCandlestickSeries({upColor: '#46e39a', downColor: '#ff6b7a', borderVisible: false,
      wickUpColor: '#46e39a', wickDownColor: '#ff6b7a'});
    series.vol = chart.addHistogramSeries({priceScaleId: 'vol', priceFormat: {type: 'volume'}, lastValueVisible: false, priceLineVisible: false});
    chart.priceScale('vol').applyOptions({scaleMargins: {top: 0.8, bottom: 0}});
    series.vwap = chart.addLineSeries({color: '#ffc048', lineWidth: 2, priceLineVisible: false, lastValueVisible: false});
    series.e9 = chart.addLineSeries({color: '#35e0ff', lineWidth: 1, priceLineVisible: false, lastValueVisible: false});
    series.e20 = chart.addLineSeries({color: '#b48cff', lineWidth: 1, priceLineVisible: false, lastValueVisible: false});
    return true;
  }
  function etDay(t) { return new Date(t * 1000).toLocaleDateString('en-US', {timeZone: ET}); }
  function ema(bars, n) {
    var k = 2 / (n + 1), out = [], prev = null;
    bars.forEach(function (b) { prev = prev == null ? b.close : b.close * k + prev * (1 - k); out.push({time: b.time, value: prev}); });
    return out;
  }
  function vwap(bars) {
    // Today's bars only (from 4:00 ET premarket), price × volume / volume.
    if (!bars.length) return [];
    var day = etDay(bars[bars.length - 1].time), pv = 0, v = 0, out = [];
    bars.forEach(function (b) {
      if (etDay(b.time) !== day) return;
      var typical = (b.high + b.low + b.close) / 3, vol = b.volume || 0;
      pv += typical * vol; v += vol;
      if (v > 0) out.push({time: b.time, value: pv / v});
    });
    return out;
  }
  function loadChart(s, fit) {
    if (!ensureChart()) { $('rp-chart-note').textContent = 'Chart library loading…'; return; }
    var id = ++reqId;
    fetch('/api/terminal/candles/' + encodeURIComponent(s) + '?interval=1m&range=1d&session=extended', {credentials: 'same-origin'})
      .then(function (r) { return r.ok ? r.json() : null; })
      .then(function (d) {
        if (id !== reqId || s !== sym) return;          // a newer stock was opened meanwhile
        var bars = ((d && d.bars) || []).filter(function (b) { return b && b.time && b.close > 0; });
        if (!bars.length) {
          series.candle.setData([]); series.vol.setData([]); series.vwap.setData([]); series.e9.setData([]); series.e20.setData([]);
          $('rp-chart-note').textContent = 'No 1-minute bars yet';
          return;
        }
        series.candle.setData(bars.map(function (b) { return {time: b.time, open: b.open, high: b.high, low: b.low, close: b.close}; }));
        series.vol.setData(bars.map(function (b) { return {time: b.time, value: b.volume || 0, color: b.close >= b.open ? 'rgba(70,227,154,.35)' : 'rgba(255,107,122,.35)'}; }));
        series.vwap.setData(vwap(bars)); series.e9.setData(ema(bars, 9)); series.e20.setData(ema(bars, 20));
        if (fit) chart.timeScale().fitContent();
        var src = d.market_data && (d.market_data.label || d.market_data.source);
        $('rp-chart-note').textContent = src ? '· ' + src : '';
      })
      .catch(function () { if (id === reqId) $('rp-chart-note').textContent = 'Chart unavailable'; });
  }

  // ── header, badges, catalyst, dilution ─────────────────────────────────
  // Webull's public quote pages use an exchange prefix; on iPhone a webull.com
  // link can hand off to the Webull app if it's installed.
  var WB_EXCH = {'NASDAQ': 'nasdaq', 'NYSE': 'nyse', 'NYSE American': 'amex', 'NYSE Arca': 'nysearca'};
  function webullUrl(s, exch) {
    var pre = WB_EXCH[exch || ''];
    return pre ? 'https://www.webull.com/quote/' + pre + '-' + s.toLowerCase()
               : 'https://www.webull.com/quote/nasdaq-' + s.toLowerCase();
  }
  function fillRow(r) {
    if (!r) return;
    if ($('rp-webull-phone') && r.symbol) $('rp-webull-phone').href = webullUrl(r.symbol, r.exchange);
    $('rp-name').textContent = r.name || '';
    $('rp-price').textContent = money(r.price);
    var g = $('rp-gain');
    g.textContent = r.gain_pct == null ? '' : (r.gain_pct > 0 ? '+' : '') + Number(r.gain_pct).toFixed(1) + '%';
    g.className = (r.gain_pct || 0) >= 0 ? 'up' : 'down';
  }
  function badges(d) {
    var box = $('rp-badges'); box.textContent = '';
    var r = d.row || {};
    if (r.halted || (d.halts || []).some(function (h) { return h.active; })) box.appendChild(el('span', 'rp-badge is-danger', 'HALTED'));
    if (r.full_match) box.appendChild(el('span', 'rp-badge is-match', '★ Full match'));
    if (r.score != null) box.appendChild(el('span', 'rp-badge', r.score + '/5 pillars'));
    if (r.rvol != null) box.appendChild(el('span', 'rp-badge', 'Rel vol ' + Number(r.rvol).toFixed(1) + 'x'));
    if (r.spread_pct != null) box.appendChild(el('span', 'rp-badge' + (r.spread_pct > 1.5 || r.spread_state === 'unreliable' ? ' is-watch' : ''), 'Spread ' + Number(r.spread_pct).toFixed(2) + '%' + (r.spread_state && r.spread_state !== 'ok' && r.spread_state !== 'wide' ? ' (' + r.spread_state + ')' : '')));
    var rk = d.risk || {};
    var DW = {confirmed: 'Dilution confirmed', potential: 'Possible dilution', unknown: 'Dilution risk unknown', none_found: 'No offering filings found'};
    if (rk.dilution) box.appendChild(el('span', 'rp-badge' + (rk.dilution === 'confirmed' ? ' is-danger' : rk.dilution === 'none_found' ? '' : ' is-watch'), DW[rk.dilution] || rk.dilution));
    else {
      var dl = d.dilution || {};
      if (dl.level === 'danger') box.appendChild(el('span', 'rp-badge is-danger', 'Recent offering'));
      else if (dl.level === 'watch') box.appendChild(el('span', 'rp-badge is-watch', 'Shelf / registration on file'));
    }
  }
  function catalyst(d) {
    var c = (d.row || {}).catalyst, box = $('rp-catalyst');
    box.textContent = '';
    if (c && c.roundup_only) { box.appendChild(el('span', 'rd-muted', 'Only in mover lists — no company news found.')); return; }
    if (!c || !c.headline) { box.appendChild(el('span', 'rd-muted', d.row && d.row.catalyst_checked ? 'No ticker-tagged news in the last 72 hours.' : 'Not checked yet.')); return; }
    var a = el('a', null, c.headline);
    if (c.url) { a.href = c.url; a.target = '_blank'; a.rel = 'noopener'; }
    box.appendChild(a);
    box.appendChild(el('small', null, ' ' + (c.source || '') + ' · ' + ago(c.published_at)));
  }
  function dilution(d) {
    var ul = $('rp-dilution'), dl = d.dilution || {}, rk = d.risk;
    ul.textContent = '';
    if (rk) {
      if (!rk.available) ul.appendChild(el('li', 'is-watch', 'Couldn’t check SEC filings' + (rk.reason ? ' (' + rk.reason + ')' : '') + ' — dilution risk unknown, not low.'));
      (rk.items || []).forEach(function (i) {
        var li = el('li', 'is-' + (i.level || 'watch'));
        var tag = i.dilution === 'confirmed' ? 'CONFIRMED · ' : i.dilution === 'potential' ? 'POTENTIAL · ' : '';
        if (i.url) { var a = el('a', null, i.form || 'source'); a.href = i.url; a.target = '_blank'; a.rel = 'noopener'; li.appendChild(a); li.appendChild(document.createTextNode(' ')); }
        else if (i.form) li.appendChild(el('b', null, i.form + ' '));
        li.appendChild(el('span', null, tag + i.why + (i.filed ? ' · ' + i.filed + (i.days_ago !== undefined && i.days_ago !== null ? ' (' + i.days_ago + 'd ago)' : '') : '')));
        ul.appendChild(li);
      });
      if (rk.available && !(rk.items || []).length) ul.appendChild(el('li', 'rd-muted', 'No offering filings, warrants, convertibles or going-concern language found in the windows checked.'));
      if (rk.note) ul.appendChild(el('li', 'rd-fine', rk.note));
      return;
    }
    if (!dl.available) { ul.appendChild(el('li', 'rd-muted', 'Couldn’t check SEC filings' + (dl.reason ? ' (' + dl.reason + ')' : '') + '.')); return; }
    if (!dl.items || !dl.items.length) { ul.appendChild(el('li', 'rd-muted', 'No shelf, registration or prospectus filings in the windows checked.')); return; }
    dl.items.forEach(function (i) {
      var li = el('li', 'is-' + i.level);
      var a = el('a', null, i.form);
      if (i.url) { a.href = i.url; a.target = '_blank'; a.rel = 'noopener'; }
      li.appendChild(a);
      li.appendChild(el('span', null, ' ' + i.why + ' · filed ' + i.filed + ' (' + i.days_ago + 'd ago)'));
      ul.appendChild(li);
    });
  }
  function loadDetail(s) {
    fetch('/api/radar/detail/' + encodeURIComponent(s), {credentials: 'same-origin'})
      .then(function (r) { return r.ok ? r.json() : null; })
      .then(function (d) { if (!d || s !== sym) return; fillRow(d.row); badges(d); catalyst(d); dilution(d); })
      .catch(function () {});
  }

  // ── Webull (Tradestaar Link on the trader's Mac) ────────────────────────
  var wbNote = $('rp-webull-note'), wbTimer = null, wbSent = '';
  function wbSay(text, bad) {
    if (!wbNote) return;
    wbNote.hidden = false;
    wbNote.textContent = '';
    wbNote.className = 'rp-wb-note' + (bad ? ' is-bad' : '');
    wbNote.appendChild(document.createTextNode(text + ' '));
    if (bad) { var a = el('a', null, 'Set up Webull link'); a.href = '/radar/webull'; wbNote.appendChild(a); }
    clearTimeout(wbTimer);
    if (!bad) wbTimer = setTimeout(function () { wbNote.hidden = true; }, 2500);
  }
  function toWebull(s) {
    if (!window.WebullLink || !s) return;
    wbSent = s;
    wbSay('Sending ' + s + ' to Webull…');
    window.WebullLink.send(s).then(function (r) {
      if (wbSent !== s) return;
      if (r.ok) wbSay(s + ' is up in Webull.'); else wbSay(r.message || 'Couldn\u2019t reach Webull.', true);
    });
  }

  // ── open / close / step ────────────────────────────────────────────────
  function mark() {
    document.querySelectorAll('.rd-row').forEach(function (tr) { tr.classList.toggle('is-selected', tr.dataset.sym === sym); });
  }
  function open(s) {
    s = String(s || '').toUpperCase();
    if (!s) return;
    if (panel.hidden) lastFocus = document.activeElement;
    var changed = s !== sym;
    sym = s;
    panel.hidden = false;
    document.body.classList.add('rp-open');
    $('rp-sym').textContent = s;
    $('rp-terminal').href = '/terminal?ticker=' + encodeURIComponent(s);
    if ($('rp-webull-phone')) $('rp-webull-phone').href = webullUrl(s, '');
    var row = (window.RadarRows || []).find(function (r) { return r.symbol === s; });
    fillRow(row);
    if (changed) {
      $('rp-badges').textContent = ''; $('rp-catalyst').textContent = '…';
      $('rp-dilution').innerHTML = '<li class="rd-muted">Checking SEC filings…</li>';
      loadDetail(s);
      loadChart(s, true);
      if (window.dpSetSymbol) window.dpSetSymbol(s);
      if (window.WebullLink && window.WebullLink.auto()) toWebull(s);
    }
    clearInterval(chartTimer);
    chartTimer = setInterval(function () { if (!document.hidden && sym) loadChart(sym, false); }, 20000);
    mark();
    try { history.replaceState(null, '', '/radar?focus=' + encodeURIComponent(s)); } catch (e) { /* ignore */ }
    panel.focus({preventScroll: true});
  }
  function close() {
    panel.hidden = true;
    document.body.classList.remove('rp-open');
    clearInterval(chartTimer);
    if (window.dpStop) window.dpStop();
    sym = '';
    mark();
    try { history.replaceState(null, '', '/radar'); } catch (e) { /* ignore */ }
    if (lastFocus && lastFocus.focus) lastFocus.focus();
  }
  function step(dir) {
    var rows = window.RadarRows || [];
    if (!rows.length) return;
    var i = rows.findIndex(function (r) { return r.symbol === sym; });
    var next = rows[Math.min(rows.length - 1, Math.max(0, (i < 0 ? 0 : i + dir)))];
    if (next) {
      open(next.symbol);
      var tr = document.querySelector('.rd-row[data-sym="' + next.symbol + '"]');
      if (tr) tr.scrollIntoView({block: 'nearest'});
    }
  }

  $('rp-close').addEventListener('click', close);
  if ($('rp-prev')) $('rp-prev').addEventListener('click', function () { step(-1); });
  if ($('rp-next')) $('rp-next').addEventListener('click', function () { step(1); });
  if ($('rp-webull')) $('rp-webull').addEventListener('click', function () { toWebull(sym); });
  var wbAuto = $('rp-webull-auto');
  if (wbAuto && window.WebullLink) {
    wbAuto.checked = window.WebullLink.auto();
    wbAuto.addEventListener('change', function () {
      window.WebullLink.setAuto(wbAuto.checked);
      if (wbAuto.checked && sym) toWebull(sym);
    });
  }
  document.addEventListener('keydown', function (e) {
    if (panel.hidden) return;
    var tag = (e.target.tagName || '').toLowerCase();
    var typing = tag === 'select' || tag === 'textarea' ||
      (tag === 'input' && !/^(checkbox|radio|button|submit)$/.test(e.target.type || ''));
    if (typing) return;
    if (e.key === 'Escape') { e.preventDefault(); close(); }
    else if (e.key === 'ArrowDown' || e.key === 'j') { e.preventDefault(); step(1); }
    else if (e.key === 'ArrowUp' || e.key === 'k') { e.preventDefault(); step(-1); }
    else if ((e.key === 'w' || e.key === 'W') && !e.metaKey && !e.ctrlKey && !e.altKey) { e.preventDefault(); toWebull(sym); }
  });
  // Live last price from the Schwab streamer (depth panel) updates the header.
  document.addEventListener('dp:quote', function (e) {
    var q = e.detail || {};
    if (q.symbol === sym && q.last != null) $('rp-price').textContent = money(q.last);
  });
  document.addEventListener('radar:rows', function (e) {
    var r = (e.detail || []).find(function (x) { return x.symbol === sym; });
    if (r && !panel.hidden) fillRow(r);
    mark();
  });
  // /radar?focus=SYM (alert links, mini Radar) opens the panel once rows load.
  var focus = (document.getElementById('radar') || {}).getAttribute ? document.getElementById('radar').getAttribute('data-focus') : '';
  if (focus) document.addEventListener('radar:rows', function once() {
    document.removeEventListener('radar:rows', once);
    open(focus);
  });

  window.RadarPanel = {open: open, close: close, current: function () { return sym; }};
})();
