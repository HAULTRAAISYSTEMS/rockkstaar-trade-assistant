/* Radar alert history & performance: /api/radar/alerts every 30 s. */
(function () {
  var body = document.getElementById('rd-perf-rows');
  if (!body) return;
  var $ = function (id) { return document.getElementById(id); };
  function el(tag, cls, text) { var n = document.createElement(tag); if (cls) n.className = cls; if (text !== undefined && text !== null) n.textContent = text; return n; }
  function pct(v) { return v === null || v === undefined ? '—' : (v > 0 ? '+' : '') + Number(v).toFixed(1) + '%'; }
  var KIND = {match: 'Scanner match', news: 'Breaking news', spike: 'Running', fast_60: 'Fast move', fast_120: 'Fast move',
              hod: 'New high', pm_high: 'PM high break', volume_surge: 'Volume surge', halt_up: 'Halt up', resumed: 'Resumed'};
  var MODE = {early: 'Early', developing: 'Developing', five: 'Five-Pillar'};
  function cell(v, title) { var td = el('td', 'rd-num ' + (v > 0 ? 'up' : v < 0 ? 'down' : 'rd-muted'), pct(v)); if (title) td.title = title; return td; }

  function summary(s) {
    var box = $('rd-perf-sum');
    box.textContent = '';
    var o = (s || {}).overall || {};
    function stat(label, val, title) { var d = el('div', 'rd-perf-stat'); d.appendChild(el('small', null, label)); d.appendChild(el('b', null, val)); if (title) d.title = title; box.appendChild(d); }
    stat('Finished alerts', String(o.alerts || 0));
    stat('Avg 15 min', pct((o.avg || {})['15']));
    stat('After costs, 15 min', pct(o.avg_net_15m), 'Spread at detection plus ' + ((s.costs || {}).slippage_pct) + '% slippage per round trip');
    stat('Up at 15 min', o.win_rate_15m === null || o.win_rate_15m === undefined ? '—' : Math.round(o.win_rate_15m * 100) + '%');
    stat('Avg max gain / loss', pct(o.avg_max_gain) + ' / ' + pct(o.avg_max_loss));
    stat('False breakouts', o.false_breakout_rate === null || o.false_breakout_rate === undefined ? '—' : Math.round(o.false_breakout_rate * 100) + '%', 'Never got 2% above the alert price and was lower 15 minutes later');
    stat('News → alert', o.avg_news_latency_s === null || o.avg_news_latency_s === undefined ? '—' : Math.round(o.avg_news_latency_s) + ' s');
    stat('Unpriced at 15 min', String(o.missing_15m || 0), 'Halted, delisted or no quote: kept and counted as missing, never dropped');
    var groups = el('div', 'rd-perf-groups');
    [['by_catalyst', 'By catalyst'], ['by_mode', 'By scanner'], ['by_session', 'By session']].forEach(function (g) {
      var data = (s || {})[g[0]] || {};
      var keys = Object.keys(data);
      if (!keys.length) return;
      var d = el('div', 'rd-perf-group');
      d.appendChild(el('h3', null, g[1]));
      var ul = el('ul');
      keys.slice(0, 8).forEach(function (k) {
        var v = data[k];
        ul.appendChild(el('li', null, (MODE[k] || k) + ': ' + v.alerts + ' · 15m ' + pct((v.avg || {})['15']) + ' · net ' + pct(v.avg_net_15m)));
      });
      d.appendChild(ul);
      groups.appendChild(d);
    });
    box.appendChild(groups);
    $('rd-perf-method').textContent = (s || {}).method || '';
  }

  function render(d) {
    body.textContent = '';
    var rows = d.history || [];
    if (!rows.length) { var td = el('td', 'rd-empty', 'No alerts yet. Each alert Radar sends is tracked here for an hour.'); td.colSpan = 11; var tr = el('tr'); tr.appendChild(td); body.appendChild(tr); }
    rows.forEach(function (a) {
      var tr = el('tr');
      tr.appendChild(el('td', 'rd-muted', new Date(a.at_epoch * 1000).toLocaleString([], {month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit'})));
      var sym = el('th', 'rd-sym'); sym.scope = 'row'; sym.textContent = a.symbol; tr.appendChild(sym);
      var k = el('td', null, (KIND[a.kind] || a.kind) + (a.mode ? ' · ' + (MODE[a.mode] || a.mode) : '') + (a.catalyst ? ' · ' + a.catalyst : ''));
      k.title = a.title || '';
      tr.appendChild(k);
      tr.appendChild(el('td', 'rd-num', '$' + Number(a.price).toFixed(a.price < 1 ? 4 : 2)));
      [1, 5, 15, 30, 60].forEach(function (m) {
        var v = (a.outcomes || {})[String(m)];
        var pending = !a.done && !(String(m) in (a.outcomes || {}));
        tr.appendChild(pending ? el('td', 'rd-num rd-muted', '…') : v === null || v === undefined ? el('td', 'rd-num rd-muted', 'no price') : cell(v));
      });
      tr.appendChild(cell(a.max_gain_pct));
      tr.appendChild(cell(a.max_loss_pct));
      body.appendChild(tr);
    });
    summary(d.stats);
  }
  function poll() {
    fetch('/api/radar/alerts', {credentials: 'same-origin', headers: {Accept: 'application/json'}})
      .then(function (r) { return r.ok ? r.json() : null; }).then(function (d) { if (d && d.ok) render(d); }).catch(function () {});
  }
  poll();
  setInterval(function () { if (!document.hidden) poll(); }, 30000);
})();
