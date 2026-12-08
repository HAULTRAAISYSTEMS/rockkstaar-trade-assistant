/* Mini Radar: the pop-out list. Polls /api/radar/scan every 3 s, marks new
   movers, chimes once for each new full match, opens charts in the main window. */
(function () {
  var $ = function (id) { return document.getElementById(id); };
  var PILLARS = ['price', 'gain', 'rvol', 'float', 'catalyst'];
  var firstSeen = {};          // symbol -> ms first seen this session
  var matched = {};            // symbols already chimed for
  var ran = {};                // runs already chimed for
  var booted = false;
  var NEW_MS = 2 * 60 * 1000;
  var soundOn = true;
  try { soundOn = localStorage.getItem('rdm_chime') !== '0'; } catch (e) { /* storage blocked */ }

  function el(tag, cls, text) {
    var n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text !== undefined && text !== null) n.textContent = text;
    return n;
  }
  function chart(sym) {
    // Webull link on: the floating Radar drives Webull Desktop instead of a tab.
    if (window.WebullLink && window.WebullLink.auto()) {
      var foot = $('rdm-foot');
      window.WebullLink.send(sym).then(function (r) {
        if (foot) foot.textContent = r.ok ? sym + ' sent to Webull.' : (r.message || 'Couldn\u2019t reach Webull.');
      });
      return;
    }
    var url = '/terminal?ticker=' + encodeURIComponent(sym);
    // One named tab for charts: reused on every tap instead of piling up tabs.
    var w = window.open(url, 'tradestaar-main');
    if (w) { try { w.focus(); } catch (e) { /* cross-window focus may be refused */ } }
  }
  function chime() {
    if (!soundOn) return;
    try {
      var Ctx = window.AudioContext || window.webkitAudioContext;
      var ctx = new Ctx(), t = ctx.currentTime;
      [880, 1320].forEach(function (f, i) {
        var o = ctx.createOscillator(), g = ctx.createGain();
        o.frequency.value = f; o.type = 'sine';
        g.gain.setValueAtTime(0.0001, t + i * 0.14);
        g.gain.exponentialRampToValueAtTime(0.2, t + i * 0.14 + 0.02);
        g.gain.exponentialRampToValueAtTime(0.0001, t + i * 0.14 + 0.25);
        o.connect(g); g.connect(ctx.destination);
        o.start(t + i * 0.14); o.stop(t + i * 0.14 + 0.3);
      });
    } catch (e) { /* audio unavailable until the user interacts */ }
  }
  function setSound(on) {
    soundOn = on;
    try { localStorage.setItem('rdm_chime', on ? '1' : '0'); } catch (e) { /* storage blocked */ }
    var b = $('rdm-sound');
    b.textContent = on ? '🔔 Chime on' : '🔕 Chime off';
    b.setAttribute('aria-pressed', on ? 'true' : 'false');
  }

  function item(r, now) {
    var li = el('li', 'rdm-row' + (r.full_match ? ' is-match' : '') + (r.halted ? ' is-halted' : ''));
    li.tabIndex = 0;
    li.setAttribute('role', 'link');
    li.setAttribute('aria-label', r.symbol + ', ' + (r.gain_pct > 0 ? 'up ' : 'down ') + Math.abs(r.gain_pct || 0).toFixed(1) + '%, ' + r.score + ' of ' + r.scored + ' pillars. Open chart.');
    li.addEventListener('click', function () { chart(r.symbol); });
    li.addEventListener('keydown', function (e) { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); chart(r.symbol); } });
    var sym = el('b', 'rdm-sym', r.symbol);
    if (r.halted) sym.appendChild(el('span', 'rd-tag rd-tag--halt', 'HALT'));
    else if (r.running) sym.appendChild(el('span', 'rd-tag rd-tag--run', '⚡'));
    else if (now - firstSeen[r.symbol] < NEW_MS) sym.appendChild(el('span', 'rd-tag rdm-new', 'NEW'));
    li.appendChild(sym);
    li.appendChild(el('span', 'rdm-px', '$' + Number(r.price).toFixed(r.price < 1 ? 4 : 2)));
    li.appendChild(el('span', 'rdm-gain ' + ((r.gain_pct || 0) >= 0 ? 'up' : 'down'), (r.gain_pct > 0 ? '+' : '') + Number(r.gain_pct || 0).toFixed(1) + '%'));
    li.appendChild(el('span', 'rdm-rv', r.rvol === null || r.rvol === undefined ? '—' : Number(r.rvol).toFixed(0) + 'x'));
    var dots = el('span', 'rd-pillbox');
    PILLARS.forEach(function (k) { dots.appendChild(el('span', 'rd-pill is-' + ((r.pillars || {})[k] || 'nodata'))); });
    li.appendChild(dots);
    return li;
  }

  function render(d) {
    var now = Date.now();
    var f = d.freshness || {level: 'red'};
    $('rdm-fresh').dataset.level = f.level;
    $('rdm-fresh').title = f.level === 'red' ? 'Stale — alerts paused' : 'Movers ' + Math.round(f.hot_age || 0) + 's old';
    $('rdm-session').textContent = (d.session && d.session.label) || '';
    $('rdm-count').textContent = (d.matches || 0) + ' ★';
    var rows = d.rows || [];
    var fresh = 0;
    rows.forEach(function (r) {
      if (!firstSeen[r.symbol]) firstSeen[r.symbol] = booted ? now : 0;   // the first load isn't "new"
      if (r.full_match && !matched[r.symbol]) {
        matched[r.symbol] = true;
        if (booted) fresh += 1;
      }
    });
    // A new runner chimes too (once per run; a fresh run after it cools chimes again).
    (d.running || []).forEach(function (x) {
      var k = x.symbol + '|' + x.since;
      if (!ran[k]) { ran[k] = true; if (booted) fresh += 1; }
    });
    rows.sort(function (a, b) { return (b.running ? 1 : 0) - (a.running ? 1 : 0); });
    if (fresh && f.level !== 'red') {
      chime();
      document.body.classList.remove('rdm-flash'); void document.body.offsetWidth; document.body.classList.add('rdm-flash');
    }
    document.title = (d.matches ? '(' + d.matches + ') ' : '') + 'Radar';
    var list = $('rdm-list');
    list.textContent = '';
    if (!rows.length) list.appendChild(el('li', 'rd-empty', d.status && d.status !== 'ok' ? d.status : 'Nothing moving on two or more pillars.'));
    rows.slice(0, 40).forEach(function (r) { list.appendChild(item(r, now)); });
    booted = true;
  }

  function poll() {
    fetch('/api/radar/scan' + ($('rdm-only').checked ? '?only=1' : ''), {credentials: 'same-origin', headers: {Accept: 'application/json'}})
      .then(function (r) { return r.ok ? r.json() : null; })
      .then(function (d) { if (d) render(d); })
      .catch(function () { $('rdm-fresh').dataset.level = 'red'; });
  }

  setSound(soundOn);
  $('rdm-sound').addEventListener('click', function () { setSound(!soundOn); if (soundOn) chime(); });
  $('rdm-only').addEventListener('change', poll);
  poll();
  // A pop-out sits beside other apps, so it keeps polling when not focused.
  setInterval(poll, 3000);
})();
