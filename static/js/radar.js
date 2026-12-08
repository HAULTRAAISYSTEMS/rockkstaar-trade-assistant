/* Tradestaar Radar — scanner grid. Polls /api/radar/scan every 3 s. */
(function () {
  var root = document.getElementById('radar');
  if (!root) return;
  var $ = function (id) { return document.getElementById(id); };
  var focus = root.getAttribute('data-focus') || '';
  var last = {};
  var PILLARS = ['price', 'gain', 'rvol', 'float', 'catalyst'];
  var NAMES = {price: 'Price', gain: 'Gain', rvol: 'Relative volume', float: 'Float', catalyst: 'Catalyst'};
  var WORD = {pass: 'pass', fail: 'fail', nodata: 'no data'};
  var RUNWORD = {spike: 'RUNNING', hod: 'NEW HIGH', halt_up: 'HALT UP'};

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

  function row(r, now) {
    var tr = el('tr', 'rd-row' + (r.full_match ? ' is-match' : '') + (r.halted ? ' is-halted' : '') + (r.symbol === focus ? ' is-focus' : ''));
    tr.dataset.sym = r.symbol;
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
    var price = el('td', 'rd-num', money(r.price));
    if (prev && prev.price !== r.price) price.classList.add(r.price > prev.price ? 'flash-up' : 'flash-down');
    tr.appendChild(price);
    tr.appendChild(el('td', 'rd-num ' + ((r.gain_pct || 0) >= 0 ? 'up' : 'down'), pct(r.gain_pct)));
    var rv = el('td', 'rd-num', r.rvol === null || r.rvol === undefined ? '—' : Number(r.rvol).toFixed(1) + 'x');
    rv.title = 'Volume ' + shares(r.volume) + ' vs 10-day average ' + shares(r.avg10_volume) + ' (' + (r.rvol_basis || '') + ')';
    tr.appendChild(rv);
    tr.appendChild(el('td', 'rd-num rd-muted', r.float_shares ? shares(r.float_shares) : 'no data'));
    var cat = el('td', 'rd-cat');
    if (r.catalyst && r.catalyst.roundup_only) {
      cat.appendChild(el('span', 'rd-muted', 'only in mover lists — no company news'));
    } else if (r.catalyst && r.catalyst.headline) {
      var link = el('a', null, r.catalyst.headline);
      if (r.catalyst.url) { link.href = r.catalyst.url; link.target = '_blank'; link.rel = 'noopener'; }
      cat.appendChild(link);
      var t = Date.parse(r.catalyst.published_at);
      cat.appendChild(el('small', null, ' ' + (r.catalyst.source || '') + (t ? ' · ' + age((now - t) / 1000) + ' ago' : '')));
    } else {
      cat.appendChild(el('span', 'rd-muted', r.pillars && r.pillars.catalyst === 'fail' ? 'none found' : 'not checked'));
    }
    tr.appendChild(cat);
    var cell = el('td', 'rd-pills');
    var pills = el('span', 'rd-pillbox');
    cell.appendChild(pills);
    PILLARS.forEach(function (k) {
      var st = (r.pillars || {})[k] || 'nodata';
      var p = el('span', 'rd-pill is-' + st);
      p.title = NAMES[k] + ': ' + WORD[st];
      p.setAttribute('aria-label', NAMES[k] + ' ' + WORD[st]);
      pills.appendChild(p);
    });
    pills.appendChild(el('b', 'rd-score', r.score + '/' + r.scored));
    tr.appendChild(cell);
    tr.appendChild(el('td', 'rd-num rd-muted', r.spread_pct === null || r.spread_pct === undefined ? '—' : Number(r.spread_pct).toFixed(2) + '%'));
    var ageSec = r.quote_epoch ? now / 1000 - r.quote_epoch : null;
    var ag = el('td', 'rd-num rd-age' + (ageSec !== null && ageSec > 120 ? ' is-stale' : ''), age(ageSec));
    ag.title = 'Time since this quote last traded or updated';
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

  function render(d) {
    var now = Date.now();
    var s = d.session || {};
    $('rd-session').textContent = s.label || 'Session';
    var f = d.freshness || {level: 'red'};
    var fr = $('rd-fresh');
    fr.dataset.level = f.level;
    $('rd-fresh-text').textContent = f.level === 'green' ? 'Live · movers ' + age(f.hot_age) + ' old'
      : f.level === 'amber' ? 'Slow · movers ' + age(f.hot_age) + ' old'
      : (d.status && d.status !== 'ok' ? d.status : 'Stale — alerts paused');
    $('rd-source').textContent = d.source || 'Schwab quotes (polled)';
    $('rd-count').textContent = (d.quoted || 0).toLocaleString() + ' of ' + (d.universe || 0).toLocaleString() + ' stocks quoted';
    $('rd-matches').textContent = (d.matches || 0) + ' full match' + (d.matches === 1 ? '' : 'es');
    var body = $('rd-rows');
    body.textContent = '';
    var rows = d.rows || [];
    if (!rows.length) {
      var td = el('td', 'rd-empty', d.status && d.status !== 'ok' ? 'No scan data: ' + d.status + '.' : 'Nothing passes two or more pillars right now.');
      td.colSpan = 9;
      var tr = el('tr'); tr.appendChild(td); body.appendChild(tr);
    }
    rows.forEach(function (r) { body.appendChild(row(r, now)); });
    window.RadarRows = rows;
    document.dispatchEvent(new CustomEvent('radar:rows', {detail: rows}));
    var next = {};
    rows.forEach(function (r) { next[r.symbol] = r; });
    last = next;
    renderRunning(d.running || [], now);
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
    var only = $('rd-only').checked ? '?only=1' : '';
    fetch('/api/radar/scan' + only, {credentials: 'same-origin', headers: {Accept: 'application/json'}})
      .then(function (r) { return r.ok ? r.json() : null; })
      .then(function (d) { if (d) render(d); })
      .catch(function () { /* keep the last view; the age column shows it growing */ });
  }

  function save(body) {
    return fetch('/api/radar/settings', {method: 'POST', credentials: 'same-origin',
      headers: {'Content-Type': 'application/json', Accept: 'application/json'}, body: JSON.stringify(body)})
      .then(function (r) { return r.ok ? r.json() : null; });
  }
  function showCrit(c) {
    var f = $('rd-crit-form');
    Object.keys(c).forEach(function (k) {
      var i = f.elements[k];
      if (!i) return;
      if (i.type === 'checkbox') i.checked = !!c[k]; else i.value = c[k];
    });
    $('rd-crit-sum').textContent = '$' + c.price_min + '–$' + c.price_max + ' · +' + c.gain_min + '% · ' + c.rvol_min +
      'x vol · float < ' + c.float_max_m + 'M · news ' + c.news_hours + 'h';
  }
  $('rd-crit-form').addEventListener('submit', function (e) {
    e.preventDefault();
    var f = e.target, body = {};
    ['price_min', 'price_max', 'gain_min', 'rvol_min', 'float_max_m', 'news_hours'].forEach(function (k) { body[k] = f.elements[k].value; });
    body.alerts = f.elements.alerts.checked;
    save(body).then(function (d) {
      $('rd-saved').textContent = d ? 'Saved' : 'Could not save';
      if (d) { showCrit(d.criteria); poll(); }
    });
  });
  $('rd-reset').addEventListener('click', function () {
    save({reset: true}).then(function (d) {
      $('rd-saved').textContent = d ? 'Defaults restored' : 'Could not save';
      if (d) { showCrit(d.criteria); poll(); }
    });
  });
  $('rd-only').addEventListener('change', poll);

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

  poll();
  setInterval(function () { if (!document.hidden) poll(); }, 3000);
  document.addEventListener('visibilitychange', function () { if (!document.hidden) poll(); });
})();
