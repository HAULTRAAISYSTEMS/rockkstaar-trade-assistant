/* Tradestaar Radar — scanner grid. Polls /api/radar/scan every 3 s. */
(function () {
  var root = document.getElementById('radar');
  if (!root) return;
  var $ = function (id) { return document.getElementById(id); };
  var focus = root.getAttribute('data-focus') || '';
  var last = {};
  var PILLARS = ['price', 'gain', 'rvol', 'float', 'catalyst'];
  var NAMES = {price: 'Price', gain: 'Gain', rvol: 'Relative volume', float: 'Float', catalyst: 'Catalyst'};
  var WORD = {pass: 'PASS', fail: 'FAIL', nodata: 'UNKNOWN'};
  var SPREADWORD = {ok: '', wide: 'wide', unreliable: 'unreliable quote', extended: 'extended hours',
                    closed: 'market closed', stale: 'stale quote', none: ''};
  var RUNWORD = {spike: 'RUNNING', hod: 'NEW HIGH', halt_up: 'HALT UP', fast_60: 'FAST MOVE', fast_120: 'FAST MOVE',
                 pm_high: 'PM HIGH BREAK', volume_surge: 'VOLUME SURGE', resumed: 'RESUMED'};
  var LABELS = {early: 'Early Detection', developing: 'Developing Momentum', five: 'Five-Pillar'};
  var crit = {};
  try { crit = JSON.parse(root.getAttribute('data-criteria') || '{}'); } catch (e) { crit = {}; }
  var mode = 'five';
  try { mode = localStorage.getItem('rdMode') || 'five'; } catch (e) {}
  if (!LABELS[mode]) mode = 'five';
  var known = {}, firstRender = true;
  function modeCrit(m) { return m === 'five' ? crit : ((crit.modes || {})[m] || {}); }
  function soundOn(m) { try { return localStorage.getItem('rdSound_' + m) === '1'; } catch (e) { return false; } }
  function beep(freq) {
    try {
      var C = window.AudioContext || window.webkitAudioContext, ctx = new C(), o = ctx.createOscillator(), g = ctx.createGain();
      o.frequency.value = freq || 660; g.gain.value = 0.05; o.connect(g); g.connect(ctx.destination); o.start(); o.stop(ctx.currentTime + 0.2);
    } catch (e) {}
  }
  function notify(title, body, sym) {
    if (!('Notification' in window) || Notification.permission !== 'granted') return;
    try {
      var n = new Notification(title, {body: body, tag: 'radar-' + sym});
      n.onclick = function () { window.focus(); if (window.RadarPanel) window.RadarPanel.open(sym); };
    } catch (e) {}
  }
  window.RadarNotify = notify;
  window.RadarBeep = beep;

  function el(tag, cls, text) {
    var n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text !== undefined && text !== null) n.textContent = text;
    return n;
  }
  function chartUrl(sym) { return '/terminal?ticker=' + encodeURIComponent(sym); }
  window.RadarChartUrl = chartUrl;
  function money(v) { return v === null || v === undefined ? '—' : '$' + Number(v).toFixed(v < 1 ? 4 : 2); }
  function pct(v) { return v === null || v === undefined ? '—' : (v > 0 ? '+' : '') + Number(v).toFixed(1) + '%'; }
  function age(sec) {
    if (sec === null || sec === undefined || isNaN(sec)) return '—';
    sec = Math.max(0, Math.round(sec));
    return sec < 60 ? sec + 's' : sec < 3600 ? Math.round(sec / 60) + 'm' : Math.round(sec / 3600) + 'h';
  }
  function shares(v) {
    if (!v) return '—';
    return v >= 1e6 ? (v / 1e6).toFixed(1) + 'M' : v >= 1e3 ? Math.round(v / 1e3) + 'K' : String(v);
  }

  var PILLETTER = {price: 'P', gain: 'G', rvol: 'V', float: 'F', catalyst: 'C'};
  function rvolText(v) {
    v = Number(v);
    return (v >= 1000 ? (v / 1000).toFixed(1) + 'K' : v.toFixed(1)) + 'x';
  }

  function row(r, now) {
    var tr = el('tr', 'rd-row' + (r.full_match ? ' is-match' : '') + (r.halted ? ' is-halted' : '') + (r.symbol === focus ? ' is-focus' : ''));
    tr.dataset.sym = r.symbol;
    tr.dataset.score = String(r.score === undefined || r.score === null ? 0 : r.score);
    tr.addEventListener('click', function (e) {
      var link = e.target.closest('a');
      if (link && !link.closest('.rd-sym')) return;          // headline links keep their own target
      if (link && (e.metaKey || e.ctrlKey || e.shiftKey)) return;   // cmd/ctrl-click: Terminal in a new tab
      e.preventDefault();
      if (window.RadarPanel) window.RadarPanel.open(r.symbol); else location.href = chartUrl(r.symbol);
    });
    if (window.RadarPanel && window.RadarPanel.current() === r.symbol) tr.classList.add('is-selected');
    var sym = el('th', 'rd-sym');
    sym.scope = 'row';
    // The Terminal chart opens any ticker; /stock/<sym> only knows stocks with
    // saved data and redirected unknown small caps to the Setups board.
    var a = el('a', null, r.symbol);
    a.href = chartUrl(r.symbol);
    a.title = 'Open ' + r.symbol + ' on the chart';
    sym.appendChild(a);
    if (r.halted) sym.appendChild(el('span', 'rd-tag rd-tag--halt', 'HALTED'));
    else if (r.running) sym.appendChild(el('span', 'rd-tag rd-tag--run', '⚡ ' + RUNWORD[r.running.kind]));
    if (r.name) sym.title = r.name;
    tr.appendChild(sym);
    var prev = last[r.symbol];
    var price = el('td', 'rd-num rd-price', money(r.price));
    if (prev && prev.price !== r.price) price.classList.add(r.price > prev.price ? 'flash-up' : 'flash-down');
    tr.appendChild(price);
    tr.appendChild(el('td', 'rd-num rd-gain ' + ((r.gain_pct || 0) >= 0 ? 'up' : 'down'), pct(r.gain_pct)));
    var rv = el('td', 'rd-num', r.rvol === null || r.rvol === undefined ? '—' : rvolText(r.rvol));
    rv.dataset.l = 'Rel vol';
    rv.title = 'Volume ' + shares(r.volume) + ' vs 10-day average ' + shares(r.avg10_volume) + ' (' + (r.rvol_basis || '') + ')';
    tr.appendChild(rv);
    var fl = el('td', 'rd-num rd-muted');
    fl.dataset.l = 'Float';
    if (r.float_basis === 'float') { fl.textContent = shares(r.float_display); fl.title = 'Float (Yahoo Finance)'; }
    else if (r.float_basis === 'outstanding') { fl.textContent = '≤' + shares(r.float_display); fl.title = 'Float unavailable; shares outstanding (SEC cover page) is ' + shares(r.float_display) + ', and float can only be lower'; }
    else if (r.float_basis === 'outstanding_over') { fl.textContent = '? (' + shares(r.float_display) + ' out.)'; fl.title = 'Float unknown; ' + shares(r.float_display) + ' shares outstanding (SEC). Unknown never counts as a pass.'; }
    else { fl.textContent = 'unknown'; fl.title = 'Float not loaded yet. Unknown never counts as a pass.'; }
    tr.appendChild(fl);
    var cat = el('td', 'rd-cat');
    var catBox = el('div', 'rd-cat-box');
    cat.appendChild(catBox);
    if (r.catalyst && r.catalyst.roundup_only) {
      catBox.appendChild(el('span', 'rd-muted', 'only in mover lists — no company news'));
    } else if (r.catalyst && r.catalyst.headline) {
      var link = el('a', 'rd-cat-h', r.catalyst.headline);
      if (r.catalyst.url) { link.href = r.catalyst.url; link.target = '_blank'; link.rel = 'noopener'; }
      link.title = r.catalyst.headline;
      catBox.appendChild(link);
      var t = Date.parse(r.catalyst.published_at);
      catBox.appendChild(el('small', 'rd-cat-s', (r.catalyst.source || '') + (t ? ' · ' + age((now - t) / 1000) + ' ago' : '')));
    } else if (r.catalyst && r.catalyst.lookup_failed) {
      catBox.appendChild(el('span', 'rd-warn', 'news lookup failed — retrying'));
    } else {
      catBox.appendChild(el('span', 'rd-muted', r.pillars && r.pillars.catalyst === 'fail' ? 'no news in window' : 'checking news…'));
    }
    tr.appendChild(cat);
    var cell = el('td', 'rd-pills');
    var pills = el('span', 'rd-pillbox');
    cell.appendChild(pills);
    PILLARS.forEach(function (k) {
      var st = (r.pillars || {})[k] || 'nodata';
      var p = el('span', 'rd-pill is-' + st, PILLETTER[k]);
      p.title = NAMES[k] + ': ' + WORD[st];
      p.setAttribute('aria-label', NAMES[k] + ' ' + WORD[st]);
      pills.appendChild(p);
    });
    pills.appendChild(el('b', 'rd-score', r.score + '/5'));
    if (r.partial_match) pills.appendChild(el('small', 'rd-partial', 'partial'));
    cell.title = PILLARS.map(function (k) { return NAMES[k] + ': ' + WORD[(r.pillars || {})[k] || 'nodata']; }).join(' · ');
    tr.appendChild(cell);
    var sp = el('td', 'rd-num rd-muted rd-spread is-' + (r.spread_state || 'none'),
      r.spread_pct === null || r.spread_pct === undefined ? '—' : Number(r.spread_pct).toFixed(2) + '%');
    if (SPREADWORD[r.spread_state]) { sp.appendChild(el('small', null, ' ' + SPREADWORD[r.spread_state])); }
    sp.dataset.l = 'Spread';
    tr.appendChild(sp);
    var ageSec = r.quote_epoch ? now / 1000 - r.quote_epoch : null;
    var closed = r.session === 'closed';
    var ag = el('td', 'rd-num rd-age' + (closed ? ' is-closed' : ageSec !== null && ageSec > 120 ? ' is-stale' : ''),
      closed ? 'closed · ' + age(ageSec) : age(ageSec));
    ag.dataset.l = 'Quote';
    ag.title = r.quote_source || 'Time since this quote last traded or updated';
    tr.appendChild(ag);
    return tr;
  }

  function renderRunning(list, now) {
    var ul = $('rd-run-list');
    if (!ul) return;
    ul.textContent = '';
    $('rd-run').classList.toggle('is-hot', list.length > 0);
    if (!list.length) { ul.appendChild(el('li', 'rd-run-empty', 'Nothing running right now.')); return; }
    list.forEach(function (x) {
      var li = el('li', 'rd-run-item is-' + x.kind);
      var b = el('button', 'rd-run-btn');
      b.type = 'button';
      b.appendChild(el('b', 'rd-run-sym', x.symbol));
      b.appendChild(el('span', 'rd-run-kind', RUNWORD[x.kind] || 'RUNNING'));
      b.appendChild(el('span', 'rd-run-px', money(x.price)));
      if (x.kind === 'halt_up') {
        b.appendChild(el('span', 'rd-run-move up', pct(x.pct) + ' today'));
      } else {
        b.appendChild(el('span', 'rd-run-move up', pct(x.pct) + ' in ' + Math.max(1, Math.round(x.minutes)) + 'm'));
        b.appendChild(el('span', 'rd-run-vol', Math.round(x.vol_x) + 'x vol'));
      }
      b.appendChild(el('small', 'rd-run-age', age(now / 1000 - x.since) + ' ago'));
      b.setAttribute('aria-label', x.symbol + ' ' + (RUNWORD[x.kind] || 'running') + ', ' + pct(x.pct) + '. Open panel.');
      b.addEventListener('click', function () {
        if (window.RadarPanel) window.RadarPanel.open(x.symbol); else location.href = chartUrl(x.symbol);
      });
      li.appendChild(b);
      ul.appendChild(li);
    });
  }

  var STATEWORD = {live: 'Live', delayed: 'Delayed', stale: 'Stale', closed: 'Closed market', missing: 'No data yet',
                   failed: 'Connection failed', off: 'Not configured'};
  function renderSources(list) {
    var ul = $('rd-sources');
    if (!ul) return;
    ul.textContent = '';
    list.forEach(function (s) {
      var li = el('li', 'rd-src is-' + s.state);
      li.appendChild(el('i', 'rd-dot'));
      li.appendChild(el('b', null, s.label));
      li.appendChild(el('span', 'rd-src-state', STATEWORD[s.state] || s.state));
      li.appendChild(el('small', null, s.last_ok ? 'last OK ' + new Date(s.last_ok * 1000).toLocaleString([], {weekday: 'short', hour: 'numeric', minute: '2-digit', second: '2-digit'}) : 'never succeeded'));
      if (s.error) li.title = s.error;
      ul.appendChild(li);
    });
  }

  var sortKey = null, sortDir = -1;
  Array.prototype.forEach.call(root.querySelectorAll('th[data-sort]'), function (th) {
    th.tabIndex = 0;
    th.classList.add('rd-sortable');
    function go() {
      var k = th.getAttribute('data-sort');
      if (sortKey === k) { sortDir = -sortDir; if (sortDir === -1) sortKey = null; } else { sortKey = k; sortDir = k === 'symbol' ? 1 : -1; }
      Array.prototype.forEach.call(root.querySelectorAll('th[data-sort]'), function (h) { h.removeAttribute('aria-sort'); });
      if (sortKey) th.setAttribute('aria-sort', sortDir > 0 ? 'ascending' : 'descending');
      poll();
    }
    th.addEventListener('click', go);
    th.addEventListener('keydown', function (e) { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); go(); } });
  });
  var SESSWORD = {pre_market: 'premarket gainers', regular: 'gainers today', after_hours: 'after-hours gainers', closed: 'gainers (last session)'};
  function renderTop(list) {
    var ol = $('rd-top');
    if (!ol) return;
    ol.textContent = '';
    if (!list.length) { ol.appendChild(el('li', 'rd-empty', 'No gainers in this price range yet.')); return; }
    list.forEach(function (g) {
      var li = el('li', 'rd-top-item');
      var b = el('button', 'rd-top-btn');
      b.type = 'button';
      b.appendChild(el('b', null, g.symbol));
      b.appendChild(el('span', 'up', pct(g.gain_pct)));
      b.appendChild(el('span', 'rd-muted', money(g.price)));
      b.appendChild(el('small', null, (g.rvol !== null && g.rvol !== undefined ? Number(g.rvol).toFixed(1) + 'x' : '') + (g.has_news ? ' · news' : '')));
      b.addEventListener('click', function () { if (window.RadarPanel) window.RadarPanel.open(g.symbol); });
      li.appendChild(b);
      ol.appendChild(li);
    });
  }
  function renderRiskBoard(list) {
    var ul = $('rd-risk');
    if (!ul) return;
    Array.prototype.slice.call(ul.querySelectorAll('.rd-risk-board, .rd-empty')).forEach(function (n) { n.remove(); });
    list.forEach(function (x) {
      x.flags.forEach(function (f) {
        var li = el('li', 'rd-risk-board is-' + f.level);
        var b = el('button', 'rd-story-sym', x.symbol);
        b.type = 'button';
        b.addEventListener('click', function () { if (window.RadarPanel) window.RadarPanel.open(x.symbol); });
        li.appendChild(b);
        li.appendChild(el('span', null, ' ' + f.why));
        ul.appendChild(li);
      });
    });
    if (!ul.children.length) ul.appendChild(el('li', 'rd-empty', 'No risk flags on the board right now.'));
  }
  function tickClock(sess) {
    var c = $('rd-clock');
    if (!c) return;
    var now = new Date();
    var et = new Date(now.toLocaleString('en-US', {timeZone: 'America/New_York'}));
    var m = et.getHours() * 60 + et.getMinutes(), dow = et.getDay();
    var marks = [[240, 'premarket opens'], [570, 'market opens'], [960, 'market closes'], [1200, 'after hours end']];
    var next = null;
    if (dow > 0 && dow < 6) { for (var i = 0; i < marks.length; i++) { if (m < marks[i][0]) { next = marks[i]; break; } } }
    var t = et.toLocaleTimeString([], {hour: 'numeric', minute: '2-digit', second: '2-digit'});
    var left = next ? next[0] * 60 - (m * 60 + et.getSeconds()) : null;
    c.textContent = t + ' ET' + (next ? ' · ' + next[1] + ' in ' + Math.floor(left / 3600) + 'h ' + Math.floor(left % 3600 / 60) + 'm' : '');
    if (sess) { var ts = $('rd-top-session'); if (ts) ts.textContent = SESSWORD[sess] || 'gainers'; }
  }
  var lastSess = null;
  setInterval(function () { tickClock(lastSess); }, 1000);

  function render(d) {
    var now = Date.now();
    lastSess = (d.session || {}).session || null;
    tickClock(lastSess);
    var sc = d.scanners || {};
    Object.keys(LABELS).forEach(function (m) {
      var b = root.querySelector('[data-count="' + m + '"]');
      if (b && sc[m]) { b.textContent = sc[m].full + (sc[m].partial ? ' · ' + sc[m].partial + ' partial' : ''); }
    });
    if (d.criteria) crit = d.criteria;
    // Desktop notification + sound for new full matches and new moves (while the page is open).
    var fresh = [];
    (d.rows || []).forEach(function (r) {
      var k = (d.scanner || mode) + '|' + r.symbol;
      if (r.full_match && !known[k]) { known[k] = 1; if (!firstRender) fresh.push(r); }
    });
    (d.running || []).forEach(function (x) {
      var k = 'run|' + x.symbol + '|' + x.kind + '|' + Math.floor(x.since);
      if (!known[k]) { known[k] = 1; if (!firstRender) notify('⚡ ' + x.symbol + ' ' + (RUNWORD[x.kind] || 'moving'), money(x.price) + ' · ' + pct(x.pct), x.symbol); }
    });
    fresh.forEach(function (r) { notify('📡 ' + LABELS[d.scanner || mode] + ' · ' + r.symbol, money(r.price) + ' · ' + pct(r.gain_pct) + ' · ' + r.score + '/5', r.symbol); });
    if (fresh.length && soundOn(d.scanner || mode)) beep();
    firstRender = false;
    var s = d.session || {};
    $('rd-session').textContent = s.label || 'Session';
    var f = d.freshness || {level: 'red'};
    var fr = $('rd-fresh');
    fr.dataset.level = f.level;
    $('rd-fresh-text').textContent = f.level === 'green' ? 'Live · movers ' + age(f.hot_age) + ' old'
      : f.level === 'amber' ? 'Slow · movers ' + age(f.hot_age) + ' old'
      : (d.status && d.status !== 'ok' ? d.status : 'Stale — alerts paused');
    var notice = $('rd-coverage');
    notice.hidden = !!d.quoted && !d.backup && !d.error;
    notice.textContent = d.error ? 'Scan interrupted. Retrying automatically.' :
      !d.quoted ? 'Waiting for current prices. News is available separately. Radar will retry automatically.' :
      d.backup ? 'Schwab unavailable. Showing recent backup trades only. Coverage may be limited before the open. Volume signals and scan alerts are paused.' : '';
    if (d.quote_notice) notice.prepend(d.quote_notice + ' ');
    if (d.sample && d.sample.length) {
      var sample = el('div', 'rd-sample');
      sample.appendChild(el('strong', '', 'Recent trades'));
      d.sample.forEach(function (q) {
        var link = el('a', '', q.symbol + ' ' + money(q.price) + ' · ' + age(now / 1000 - q.quote_epoch) + ' ago');
        link.href = chartUrl(q.symbol);
        link.title = q.quote_source;
        sample.appendChild(link);
      });
      notice.appendChild(sample);
    }
    root.dataset.quotes = d.quoted ? 'ready' : 'waiting';
    $('rd-source').textContent = d.source || 'Schwab quotes (polled)';
    $('rd-count').textContent = (d.quoted || 0).toLocaleString() + ' of ' + (d.universe || 0).toLocaleString() + ' stocks quoted';
    $('rd-matches').textContent = (d.matches || 0) + ' full (5/5) · ' + (d.partials || 0) + ' partial';
    var b = d.board || {};
    var bd = $('rd-board');
    if (bd) { bd.dataset.state = b.state || 'missing'; bd.textContent = b.text || 'No data yet'; }
    renderSources(d.sources || []);
    var body = $('rd-rows');
    body.textContent = '';
    var rows = d.rows || [];
    if (!rows.length) {
      var td = el('td', 'rd-empty', d.backup && d.quoted ? 'Waiting for enough data to confirm momentum.' : d.status && d.status !== 'ok' ? 'No scan data: ' + d.status + '.' : 'Nothing passes two or more pillars right now.');
      td.colSpan = 9;
      var tr = el('tr'); tr.appendChild(td); body.appendChild(tr);
    }
    if (sortKey) {
      rows = rows.slice().sort(function (a, b) {
        var x = a[sortKey], y = b[sortKey];
        if (x === null || x === undefined) return 1;
        if (y === null || y === undefined) return -1;
        return (x > y ? 1 : x < y ? -1 : 0) * sortDir;
      });
    }
    rows.forEach(function (r) { body.appendChild(row(r, now)); });
    renderTop(d.top_gainers || []);
    renderRiskBoard(d.risk_board || []);
    window.RadarRows = rows;
    document.dispatchEvent(new CustomEvent('radar:rows', {detail: rows}));
    var next = {};
    rows.forEach(function (r) { next[r.symbol] = r; });
    last = next;
    renderRunning(d.running || [], now);
    if (d.backup || !d.quoted) $('rd-run-list').textContent = 'Waiting for price and volume data.';
    var hl = $('rd-halts');
    hl.textContent = '';
    var halts = d.halts || [];
    if (!halts.length) hl.appendChild(el('li', 'rd-empty', 'No halts today yet.'));
    halts.forEach(function (h) {
      var li = el('li', 'rd-halt' + (h.active ? ' is-active' : ''));
      li.appendChild(el('b', null, h.symbol));
      li.appendChild(el('span', null, (h.active ? 'Halted' : 'Resumed') + ' · ' + (h.reason || '')));
      var t = Date.parse(h.active ? h.halted_at : h.resumed_at);
      if (t) li.appendChild(el('small', null, new Date(t).toLocaleTimeString([], {hour: 'numeric', minute: '2-digit'})));
      hl.appendChild(li);
    });
  }

  function poll() {
    var q = '?mode=' + encodeURIComponent(mode) + ($('rd-only').checked ? '&only=1' : '');
    fetch('/api/radar/scan' + q, {credentials: 'same-origin', headers: {Accept: 'application/json'}})
      .then(function (r) { return r.ok ? r.json() : null; })
      .then(function (d) { if (!d) throw new Error(); render(d); })
      .catch(function () {
        $('rd-coverage').hidden = false;
        $('rd-coverage').textContent = 'Connection interrupted. Displayed prices may be stale. Retrying…';
        $('rd-fresh').dataset.level = 'red';
        $('rd-fresh-text').textContent = 'Disconnected';
        $('rd-board').textContent = 'Update failed';
      });
  }

  function save(body) {
    return fetch('/api/radar/settings', {method: 'POST', credentials: 'same-origin',
      headers: {'Content-Type': 'application/json', Accept: 'application/json'}, body: JSON.stringify(body)})
      .then(function (r) { return r.ok ? r.json() : null; });
  }
  function showCrit(all) {
    if (all) crit = all;
    var c = modeCrit(mode);
    var f = $('rd-crit-form');
    f.elements.mode.value = mode;
    ['price_min', 'price_max', 'gain_min', 'rvol_min', 'float_max_m', 'news_hours', 'alerts'].forEach(function (k) {
      var i = f.elements[k];
      if (!i || c[k] === undefined) return;
      if (i.type === 'checkbox') i.checked = !!c[k]; else i.value = c[k];
    });
    $('rd-sound-mode').checked = soundOn(mode);
    $('rd-crit-label').textContent = LABELS[mode];
    $('rd-grid-label').textContent = LABELS[mode];
    root.dataset.priceMin = c.price_min; root.dataset.priceMax = c.price_max;
    $('rd-crit-sum').textContent = '$' + c.price_min + '–$' + c.price_max + ' · +' + c.gain_min + '% · ' + c.rvol_min +
      'x vol · float < ' + c.float_max_m + 'M · news ' + c.news_hours + 'h';
  }
  $('rd-crit-form').addEventListener('submit', function (e) {
    e.preventDefault();
    var f = e.target, body = {};
    ['price_min', 'price_max', 'gain_min', 'rvol_min', 'float_max_m', 'news_hours'].forEach(function (k) { body[k] = f.elements[k].value; });
    body.alerts = f.elements.alerts.checked;
    body.mode = mode;
    save(body).then(function (d) {
      $('rd-saved').textContent = d ? 'Saved' : 'Could not save';
      if (d) { showCrit(d.criteria); poll(); }
    });
  });
  $('rd-reset').addEventListener('click', function () {
    save({reset: true, mode: mode}).then(function (d) {
      $('rd-saved').textContent = d ? 'Defaults restored' : 'Could not save';
      if (d) { showCrit(d.criteria); poll(); }
    });
  });
  $('rd-only').addEventListener('change', poll);
  function setMode(m) {
    mode = m;
    try { localStorage.setItem('rdMode', m); } catch (e) {}
    Array.prototype.forEach.call(root.querySelectorAll('.rd-tab'), function (t) {
      var on = t.getAttribute('data-mode') === m;
      t.classList.toggle('is-on', on);
      t.setAttribute('aria-selected', on ? 'true' : 'false');
    });
    showCrit();
    poll();
  }
  Array.prototype.forEach.call(root.querySelectorAll('.rd-tab'), function (t) {
    t.addEventListener('click', function () { setMode(t.getAttribute('data-mode')); });
  });
  $('rd-sound-mode').addEventListener('change', function () {
    try { localStorage.setItem('rdSound_' + mode, this.checked ? '1' : '0'); } catch (e) {}
    if (this.checked) beep();
  });
  var af = $('rd-alert-form');
  if (af) af.addEventListener('submit', function (e) {
    e.preventDefault();
    var body = {};
    ['cooldown_min', 'fast60_pct', 'fast120_pct', 'fast_vol_x', 'news_min_score'].forEach(function (k) { body[k] = af.elements[k].value; });
    body.news_alerts = af.elements.news_alerts.checked;
    body.momentum_alerts = af.elements.momentum_alerts.checked;
    save(body).then(function (d) {
      $('rd-alert-saved').textContent = d ? 'Saved' : 'Could not save';
      if (d) { crit = d.criteria; poll(); }
    });
  });
  var nb = $('rd-notify-btn');
  function nbState() {
    if (!nb) return;
    if (!('Notification' in window)) { nb.textContent = 'Desktop notifications not supported here'; nb.disabled = true; }
    else if (Notification.permission === 'granted') { nb.textContent = 'Desktop notifications on'; nb.disabled = true; }
    else if (Notification.permission === 'denied') { nb.textContent = 'Notifications blocked in browser settings'; nb.disabled = true; }
  }
  if (nb) nb.addEventListener('click', function () { Notification.requestPermission().then(nbState); });
  nbState();
  setMode(mode);

  // Pop out: a mini Radar that floats over other apps. Chrome and Edge on a
  // computer support an always-on-top window (Document Picture-in-Picture);
  // elsewhere it opens as a small separate window.
  var pop = $('rd-popout');
  if (pop) pop.addEventListener('click', function () {
    var url = '/radar/mini';
    if ('documentPictureInPicture' in window) {
      window.documentPictureInPicture.requestWindow({width: 380, height: 560}).then(function (w) {
        var d = w.document;
        d.title = 'Radar';
        var css = d.createElement('style');
        css.textContent = 'html,body{margin:0;height:100%;background:#050a14}iframe{border:0;width:100%;height:100%}';
        d.head.appendChild(css);
        var f = d.createElement('iframe');
        f.src = url + '?pip=1';
        f.title = 'Radar mini scanner';
        d.body.appendChild(f);
      }).catch(function () { window.open(url, 'tsradar', 'popup,width=400,height=640'); });
    } else {
      window.open(url, 'tsradar', 'popup,width=400,height=640');
    }
  });

  setInterval(function () { if (!document.hidden) poll(); }, 3000);
  document.addEventListener('visibilitychange', function () { if (!document.hidden) poll(); });
})();
