/* Fear & Greed card on the Command Center (data: /api/market-mood). */
(function () {
  'use strict';
  var card = document.getElementById('fg-card');
  if (!card) return;
  var $ = function (id) { return document.getElementById(id); };
  var esc = function (s) { return String(s == null ? '' : s).replace(/[&<>"']/g, function (c) { return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]; }); };
  var CX = 130, CY = 130, R = 104;
  var BANDS = [[0, 25, 'xf'], [25, 45, 'f'], [45, 55, 'n'], [55, 75, 'g'], [75, 100, 'xg']];
  var TONE = { 'Extreme fear': 'xf', 'Fear': 'f', 'Neutral': 'n', 'Greed': 'g', 'Extreme greed': 'xg' };

  function pt(score, r) {
    var a = Math.PI * (1 - score / 100);
    return [CX + r * Math.cos(a), CY - r * Math.sin(a)];
  }
  function arc(a, b) {
    var p = pt(a + 0.6, R), q = pt(b - 0.6, R);
    return 'M' + p[0].toFixed(1) + ' ' + p[1].toFixed(1) + ' A' + R + ' ' + R + ' 0 0 1 ' + q[0].toFixed(1) + ' ' + q[1].toFixed(1);
  }
  $('fg-bands').innerHTML = BANDS.map(function (b) { return '<path class="fg-band fg-' + b[2] + '" d="' + arc(b[0], b[1]) + '"/>'; }).join('');

  function needle(score) {
    var tip = pt(score, R - 16);
    var n = $('fg-needle');
    n.setAttribute('x2', tip[0].toFixed(1));
    n.setAttribute('y2', tip[1].toFixed(1));
  }

  // Watchlist names in a buy zone (the Signals card loads them): shown when the crowd is fearful.
  function zoneNames() {
    var z = window.__cmd27Zones || {};
    return Object.keys(z).map(function (k) { return z[k]; })
      .filter(function (x) { return x && x.available && (x.zone === 'load' || x.zone === 'accumulate'); })
      .sort(function (a, b) { return a.price / a.accum_top - b.price / b.accum_top; })
      .slice(0, 5).map(function (x) { return String(x.ticker).toUpperCase(); });
  }

  var last = null;
  function renderNote() {
    if (!last || !last.known) return;
    var box = $('fg-note'), names = last.score < 45 ? zoneNames() : [];
    var thesis = (document.getElementById('cmd27-signals') || {}).getAttribute ? document.getElementById('cmd27-signals').getAttribute('data-thesis-url') || '/thesis' : '/thesis';
    box.innerHTML = '<p>' + esc(last.note.invest) + '</p>' +
      (names.length ? '<p class="fg-names">In your buy zones: ' + names.map(function (t) { return '<a href="' + thesis + '?ticker=' + encodeURIComponent(t) + '">' + esc(t) + '</a>'; }).join(' ') + '</p>' : '') +
      '<p>' + esc(last.note.trade) + '</p>';
    box.hidden = false;
  }

  function render(d) {
    last = d;
    if (!d || !d.known) {
      $('fg-label').textContent = (d && d.error) || 'Fear & Greed is unavailable right now.';
      $('fg-trend').textContent = 'Unavailable';
      return;
    }
    var tone = TONE[d.label] || 'n';
    card.className = card.className.replace(/\bfg-is-\S+/g, '') + ' fg-is-' + tone;
    needle(d.score);
    $('fg-score').textContent = d.score;
    $('fg-label').textContent = d.label;
    $('fg-trend').textContent = d.trend ? (d.trend === 'steady' ? 'Steady this week' : 'Moving ' + d.trend) : d.label;
    var h = d.history || {};
    $('fg-hist').innerHTML = [['yesterday', 'Prev. close'], ['week', '1 week ago'], ['month', '1 month ago'], ['year', '1 year ago']]
      .filter(function (k) { return h[k[0]]; })
      .map(function (k) { return '<span><small>' + k[1] + '</small><b class="fg-t-' + (TONE[h[k[0]].label] || 'n') + '">' + h[k[0]].score + '</b></span>'; }).join('');
    $('fg-parts').innerHTML = d.parts.map(function (p) {
      return '<li title="' + esc(p.how) + '"><span><b>' + esc(p.name) + '</b><small>' + esc(p.how) + '</small></span>' +
        '<i class="fg-meter"><i class="fg-' + (TONE[p.label] || 'n') + '" style="width:' + Math.max(4, p.score) + '%"></i></i>' +
        '<em class="fg-t-' + (TONE[p.label] || 'n') + '">' + esc(p.label) + '</em></li>';
    }).join('');
    var link = ' <a href="' + esc(d.compare_url) + '" target="_blank" rel="noopener">Open on CNN →</a>';
    if (d.source === 'cnn') {
      var when = d.updated ? new Date(d.updated) : null;
      $('fg-src').textContent = 'CNN';
      $('fg-foot').innerHTML = 'Source: CNN Business Fear &amp; Greed Index' + (when && !isNaN(when) ? ', updated ' + esc(when.toLocaleString([], { month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit' })) : '') + '.' +
        (d.own ? ' Tradestaar\'s own read from market prices: <b class="fg-t-' + (TONE[d.own.label] || 'n') + '">' + d.own.score + ' ' + esc(d.own.label) + '</b>.' : '') + link;
    } else {
      $('fg-src').textContent = 'Tradestaar';
      $('fg-foot').innerHTML = "CNN's number isn't available right now, so this is Tradestaar's own index, built with CNN's method from daily prices (" + esc(d.inputs) + ').' + link;
    }
    renderNote();
  }

  // The server says how often to check: 5 min while the market is open, an hour when closed.
  var timer = null;
  function next(sec) { clearTimeout(timer); timer = setTimeout(load, Math.max(60, sec || 900) * 1000); }
  function load() {
    if (document.hidden) { next(60); return; }
    fetch(card.getAttribute('data-url'), { cache: 'no-store', headers: { Accept: 'application/json' } })
      .then(function (r) { return r.json(); }).then(function (d) { render(d); next(d && d.refresh_s); })
      .catch(function () { render(last && last.known ? last : { known: false, error: 'Could not load Fear & Greed — it retries in a few minutes.' }); next(300); });
  }
  load();
  // Coming back to the tab after a while: refresh right away.
  var hiddenAt = 0;
  document.addEventListener('visibilitychange', function () {
    if (document.hidden) hiddenAt = Date.now();
    else if (hiddenAt && Date.now() - hiddenAt > 5 * 60 * 1000) load();
  });
  // Buy-zone names arrive later from the Signals card.
  document.addEventListener('cmd27:flags', renderNote);
})();
