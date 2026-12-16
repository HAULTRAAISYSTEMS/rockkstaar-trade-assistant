/* Radar news: Breaking News live feed and Breaking Before the Move.
   Polls /api/radar/news every 5 s; the server holds the real-time stream. */
(function () {
  var root = document.getElementById('radar');
  if (!root) return;
  var $ = function (id) { return document.getElementById(id); };
  var seen = {}, first = true, open = {};
  var DIR = {bullish: 'Bullish', bearish: 'Bearish', neutral: 'Neutral', uncertain: 'Uncertain'};
  var DIL = {confirmed: 'Dilution confirmed', potential: 'Possible dilution', unknown: 'Dilution risk: unknown'};
  var STATE = {live: 'News stream live', failed: 'News stream reconnecting', missing: 'News stream starting', off: 'News stream not configured'};

  function el(tag, cls, text) {
    var n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text !== undefined && text !== null) n.textContent = text;
    return n;
  }
  function money(v) { return v === null || v === undefined ? '—' : '$' + Number(v).toFixed(v < 1 ? 4 : 2); }
  function pct(v) { return v === null || v === undefined ? '—' : (v > 0 ? '+' : '') + Number(v).toFixed(1) + '%'; }
  function age(sec) {
    if (sec === null || sec === undefined || isNaN(sec)) return '—';
    sec = Math.max(0, Math.round(sec));
    return sec < 60 ? sec + 's' : sec < 3600 ? Math.floor(sec / 60) + 'm' : Math.floor(sec / 3600) + 'h ' + Math.floor(sec % 3600 / 60) + 'm';
  }
  function shares(v) { return !v ? '—' : v >= 1e6 ? (v / 1e6).toFixed(1) + 'M' : Math.round(v / 1e3) + 'K'; }
  function clock(iso) { var t = Date.parse(iso); return t ? new Date(t).toLocaleTimeString([], {hour: 'numeric', minute: '2-digit', second: '2-digit'}) : '—'; }
  function webull(sym) { return 'https://www.webull.com/quote/nasdaq-' + sym.toLowerCase(); }

  function beep() {
    try {
      var C = window.AudioContext || window.webkitAudioContext;
      var ctx = new C(), o = ctx.createOscillator(), g = ctx.createGain();
      o.frequency.value = 880; g.gain.value = 0.05; o.connect(g); g.connect(ctx.destination);
      o.start(); o.stop(ctx.currentTime + 0.18);
    } catch (e) { /* no audio */ }
  }

  function item(it, compact) {
    var li = el('li', 'rd-story is-' + (it.direction || 'neutral') + (it.recycled ? ' is-recycled' : '') + ((it.score || 0) >= 60 ? ' is-strong' : ''));
    var top = el('div', 'rd-story-top');
    var sc = el('b', 'rd-story-score', it.score === null || it.score === undefined ? '—' : String(it.score));
    sc.title = 'Catalyst strength 0–100 (rules below). Not a probability of a price move.';
    top.appendChild(sc);
    var syms = el('span', 'rd-story-syms');
    (it.symbols || []).slice(0, 4).forEach(function (s, i) {
      var b = el('button', 'rd-story-sym', s);
      b.type = 'button';
      b.title = 'Open ' + s + ' in the side panel';
      b.addEventListener('click', function () { if (window.RadarPanel) window.RadarPanel.open(s); else location.href = '/terminal?ticker=' + s; });
      syms.appendChild(b);
    });
    top.appendChild(syms);
    top.appendChild(el('span', 'rd-story-tag', (it.label || 'News') + ' · ' + (DIR[it.direction] || '—')));
    if (it.recycled) top.appendChild(el('span', 'rd-story-flag', 'RECYCLED'));
    top.appendChild(el('small', 'rd-story-age', age(it.age_s) + ' old'));
    li.appendChild(top);
    var h = el(it.url ? 'a' : 'span', 'rd-story-head', it.headline);
    if (it.url) { h.href = it.url; h.target = '_blank'; h.rel = 'noopener'; }
    li.appendChild(h);
    var nums = el('div', 'rd-story-nums');
    function n(label, val, title) { var x = el('span', null); x.appendChild(el('small', null, label)); x.appendChild(el('b', null, val)); if (title) x.title = title; nums.appendChild(x); }
    n('Price', money(it.price));
    n('Day', pct(it.gain_pct));
    n('Since news', pct(it.move_since_pct), it.price_at_detect ? ('From ' + money(it.price_at_detect) + (it.price_is_publication ? ' (seen within 2 min of publication)' : ' when Tradestaar detected it')) : 'No price when detected');
    n('Rel vol', it.rvol === null || it.rvol === undefined ? '—' : Number(it.rvol).toFixed(1) + 'x');
    n('Float', it.float ? shares(it.float) : it.outstanding ? '≤' + shares(it.outstanding) : 'unknown');
    n('Spread', it.spread_pct === null || it.spread_pct === undefined ? '—' : Number(it.spread_pct).toFixed(2) + '%');
    li.appendChild(nums);
    if (!compact) {
      var meta = el('div', 'rd-story-meta');
      meta.appendChild(el('span', null, (it.source || 'Benzinga') + ' · published ' + clock(it.published_at) + ' · detected ' + clock(it.detected_at) +
        (it.latency_s !== null && it.latency_s !== undefined ? ' (' + age(it.latency_s) + ' after publication)' : '')));
      li.appendChild(meta);
    }
    var act = el('div', 'rd-story-act');
    var lead = it.lead || (it.symbols || [])[0];
    if (lead) {
      var cp = el('button', 'rd-btn rd-btn--sm', 'Copy ' + lead);
      cp.type = 'button';
      cp.addEventListener('click', function () {
        if (navigator.clipboard) navigator.clipboard.writeText(lead).then(function () { cp.textContent = 'Copied'; setTimeout(function () { cp.textContent = 'Copy ' + lead; }, 1200); });
      });
      act.appendChild(cp);
      var wb = el('a', 'rd-btn rd-btn--sm', 'Webull ↗');
      wb.href = webull(lead); wb.target = '_blank'; wb.rel = 'noopener';
      wb.title = 'Opens the Webull quote page (hands off to the app on phones where Webull supports it)';
      act.appendChild(wb);
    }
    var det = el('details', 'rd-story-why');
    if (open[it.id]) det.open = true;
    det.addEventListener('toggle', function () { open[it.id] = det.open; });
    det.appendChild(el('summary', null, 'Why this score · ' + (it.confidence || 'low') + ' confidence · ' + (DIL[it.dilution] || DIL.unknown)));
    var ul = el('ul');
    (it.parts || []).forEach(function (p) { ul.appendChild(el('li', null, '+' + p.points + ' ' + p.name + ' — ' + p.why)); });
    if (it.recycled) ul.appendChild(el('li', null, 'Capped at 20: a near-identical headline on this ticker ran in the last 7 days.'));
    det.appendChild(ul);
    if (it.summary) det.appendChild(el('p', 'rd-story-sum', it.summary));
    if (it.ai && it.ai.why_it_matters) {
      var ai = el('div', 'rd-story-ai');
      ai.appendChild(el('b', null, 'AI review (story text only): '));
      ai.appendChild(document.createTextNode(it.ai.why_it_matters + ' · ' + (DIR[it.ai.direction] || '') + ' · dilution ' + (it.ai.dilution_risk || 'unknown') + ' · ' + (it.ai.confidence || '') + ' confidence'));
      det.appendChild(ai);
    }
    act.appendChild(det);
    li.appendChild(act);
    return li;
  }

  function inRange(it) {
    if (!$('rd-news-range').checked) return true;
    var lo = parseFloat(root.dataset.priceMin), hi = parseFloat(root.dataset.priceMax);
    return it.price !== null && it.price !== undefined && it.price >= lo && it.price <= hi;
  }

  function render(d) {
    var st = d.status || {};
    var state = !st.configured ? 'off' : st.connected ? 'live' : st.error ? 'failed' : 'missing';
    var chip = $('rd-news-state');
    chip.dataset.state = state;
    chip.textContent = STATE[state] + (st.last_message_at ? ' · last story ' + age(Date.now() / 1000 - st.last_message_at) + ' ago' : '');
    if (st.error && state !== 'live') chip.title = st.error;
    var bl = $('rd-before-list');
    bl.textContent = '';
    var before = d.before || [];
    if (!before.length) bl.appendChild(el('li', 'rd-empty', root.dataset.quotes === 'waiting' ? 'Waiting for prices to measure moves since the news.' : 'Nothing fresh and significant that hasn\'t already moved.'));
    before.forEach(function (it) { bl.appendChild(item(it, true)); });
    var fl = $('rd-feed-list');
    fl.textContent = '';
    var items = (d.items || []).filter(inRange);
    if (!items.length) fl.appendChild(el('li', 'rd-empty', (d.items || []).length ? 'No stories with a verified price in range. Uncheck “Only my price range” to see all news.' : st.configured === false ? 'News stream not configured.' : 'No company stories in the last 24 hours.'));
    var fresh = false;
    items.slice(0, 60).forEach(function (it) {
      if (!seen[it.id]) { seen[it.id] = 1; if (!first && (it.score || 0) >= 60 && !it.recycled) fresh = true; }
      fl.appendChild(item(it, false));
    });
    if (fresh && $('rd-news-sound').checked) beep();
    var rk = $('rd-risk');
    if (rk) {
      Array.prototype.slice.call(rk.querySelectorAll('.rd-risk-news')).forEach(function (n) { n.remove(); });
      (d.items || []).filter(function (it) { return ['offering', 'reverse_split', 'going_concern'].indexOf(it.category) >= 0 && !it.recycled; })
        .slice(0, 10).forEach(function (it) {
          var li = el('li', 'rd-risk-news is-' + (it.category === 'reverse_split' ? 'watch' : 'danger'));
          var b = el('button', 'rd-story-sym', it.lead);
          b.type = 'button';
          b.addEventListener('click', function () { if (window.RadarPanel) window.RadarPanel.open(it.lead); });
          li.appendChild(b);
          var a = el('a', null, ' ' + it.headline);
          if (it.url) { a.href = it.url; a.target = '_blank'; a.rel = 'noopener'; }
          li.appendChild(a);
          li.appendChild(el('small', null, ' · ' + (DIL[it.dilution] || it.label) + ' · ' + age(it.age_s) + ' ago'));
          rk.insertBefore(li, rk.firstChild);
        });
      var empty = rk.querySelector('.rd-empty');
      if (empty && rk.children.length > 1) empty.remove();
    }
    first = false;
  }

  function poll() {
    fetch('/api/radar/news', {credentials: 'same-origin', headers: {Accept: 'application/json'}})
      .then(function (r) { return r.ok ? r.json() : null; })
      .then(function (d) { if (!d) throw new Error(); render(d); })
      .catch(function () {
        $('rd-news-state').textContent = 'News update failed · retrying';
        $('rd-news-state').dataset.state = 'failed';
      });
  }
  try { $('rd-news-sound').checked = localStorage.getItem('rdNewsSound') === '1'; } catch (e) {}
  $('rd-news-sound').addEventListener('change', function () { try { localStorage.setItem('rdNewsSound', this.checked ? '1' : '0'); } catch (e) {} });
  $('rd-news-range').addEventListener('change', poll);
  poll();
  setInterval(function () { if (!document.hidden) poll(); }, 5000);
})();
