/* Risk Center page: reads /api/wealth/risk and draws the KPIs, flags,
   weight-vs-risk bars, sector bars, stress table, correlation grid and
   fund overlap. */
(function () {
  'use strict';
  var root = document.getElementById('risk');
  if (!root) return;
  var API = root.getAttribute('data-api'), account = root.getAttribute('data-account') || '';
  function f(n) { return root.querySelector('[data-f="' + n + '"]'); }
  function set(n, t) { var el = f(n); if (el) el.textContent = t == null ? '' : t; }
  function num(v) { return typeof v === 'number' && isFinite(v); }
  function esc(s) { return String(s == null ? '' : s).replace(/[&<>"']/g, function (c) { return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]; }); }
  function money(v) { if (!num(v)) return '—'; var n = v < 0; return (n ? '−$' : '$') + Math.abs(v).toLocaleString('en-US', { maximumFractionDigits: 0 }); }
  function pct(v, d) { return num(v) ? (v * 100).toFixed(d == null ? 1 : d) + '%' : '—'; }
  function spct(v, d) { return num(v) ? (v >= 0 ? '+' : '−') + Math.abs(v * 100).toFixed(d == null ? 1 : d) + '%' : '—'; }
  function months(m) {
    if (m == null) return 'over 40 yrs';
    if (m === 0) return 'no loss';
    var y = Math.floor(m / 12), r = m % 12;
    return (y ? y + ' yr' + (y > 1 ? 's' : '') : '') + (y && r ? ' ' : '') + (r ? r + ' mo' : '');
  }
  function monthYear(iso) { if (!iso) return '—'; var p = iso.split('-'); return new Date(+p[0], +p[1] - 1, 1).toLocaleString('en-US', { month: 'short', year: 'numeric' }); }
  function state(n) { root.querySelectorAll('[data-state]').forEach(function (el) { el.hidden = el.getAttribute('data-state') !== n; }); }

  function load() {
    state('loading');
    var q = [], rec = document.getElementById('rk-recovery').value;
    if (account) q.push('p=' + encodeURIComponent(account));
    if (rec !== '') q.push('recovery=' + encodeURIComponent(rec));
    fetch(API + (q.length ? '?' + q.join('&') : ''), { credentials: 'same-origin', cache: 'no-store' })
      .then(function (r) { return r.json().then(function (j) { return { ok: r.ok, j: j }; }); })
      .then(function (res) {
        var d = res.j || {};
        if (!res.ok || !d.ok) throw new Error(d.error || 'Risk data is unavailable right now.');
        state('ready');
        render(d);
      })
      .catch(function (e) { set('error', e.message); state('error'); });
  }

  function level(v, warn, high) { return !num(v) ? '' : v >= high ? 'lvl-high' : v >= warn ? 'lvl-warn' : 'lvl-ok'; }

  function render(d) {
    var c = d.concentration, m = d.measured, pos = d.position || {};
    set('scope', d.account || 'All accounts');
    var src = f('source');
    var stale = (pos.stale || []).length;
    src.textContent = 'Prices: ' + ((pos.sources || []).join(', ') || 'unknown') + (pos.latest_price ? ' · ' + String(pos.latest_price).slice(0, 16).replace('T', ' ') : '') + (stale ? ' · ' + stale + ' old' : '');
    src.className = 'rk-source' + (stale ? ' is-stale' : ''); src.hidden = false;

    var b = f('beta'); b.textContent = num(m.beta) ? m.beta.toFixed(2) : '—'; b.className = level(m.beta, 1.15, 1.4);
    set('beta-note', num(m.beta) ? (m.beta > 1.05 ? 'swings harder than the S&P 500' : m.beta < 0.95 ? 'calmer than the S&P 500' : 'moves with the S&P 500') : 'needs price history');
    var v = f('vol'); v.textContent = pct(m.volatility, 0); v.className = level(m.volatility, 0.25, 0.4);
    set('vol-note', num(m.volatility) ? 'S&P 500 is usually ~15–20%' : 'needs price history');
    var dd = f('mdd'); dd.textContent = num(m.max_drawdown) ? spct(m.max_drawdown, 0) : '—'; dd.className = num(m.max_drawdown) ? level(-m.max_drawdown, 0.15, 0.3) : '';
    set('mdd-note', m.drawdown_window ? monthYear(m.drawdown_window[0]) + ' → ' + monthYear(m.drawdown_window[1]) : (m.history_days ? '' : 'needs price history'));
    var co = f('corr'); co.textContent = num(m.avg_correlation) ? m.avg_correlation.toFixed(2) : '—'; co.className = level(m.avg_correlation, 0.55, 0.75);
    set('corr-note', num(m.avg_correlation) ? (m.avg_correlation >= 0.55 ? 'holdings move together' : 'some independence') : 'needs 2+ holdings');
    var eff = f('eff'); eff.textContent = num(c.effective_holdings) ? c.effective_holdings.toFixed(1) : '—'; eff.className = num(c.effective_holdings) ? (c.effective_holdings < 3 ? 'lvl-high' : c.effective_holdings < 6 ? 'lvl-warn' : 'lvl-ok') : '';
    set('cash', pct(c.cash_weight, 1)); set('cash-note', money(c.cash) + ' of ' + money(c.total));

    var fl = f('flags');
    fl.innerHTML = (c.flags || []).map(function (x) { return '<div class="rk-flag ' + x.level + '"><i>' + (x.level === 'high' ? 'HIGH' : 'WATCH') + '</i>' + esc(x.text) + '</div>'; }).join('');
    fl.hidden = !(c.flags || []).length;

    var share = {}; (m.risk_contribution || []).forEach(function (r) { share[r.ticker] = r.risk_share; });
    var maxW = Math.max.apply(null, c.rows.map(function (r) { return Math.max(r.weight, share[r.ticker] || 0); }).concat([0.01]));
    f('weights').innerHTML = c.rows.slice(0, 14).map(function (r) {
      var s = share[r.ticker], cls = r.weight >= 0.35 ? ' too' : r.weight >= 0.2 ? ' hot' : '';
      return '<div class="rk-bar" title="' + esc(r.sector) + '"><span class="nm" data-tk-logo="' + esc(r.ticker) + '">' + esc(r.ticker) + '</span><span class="tr"><span class="w' + cls + '" style="width:' + (r.weight / maxW * 100).toFixed(1) + '%"></span>' +
        (num(s) ? '<span class="r" style="left:calc(' + Math.min(100, Math.max(0, s) / maxW * 100).toFixed(1) + '% - 1px)" title="Risk share ' + pct(s) + '"></span>' : '') +
        '</span><span class="v"><b>' + pct(r.weight) + '</b>' + (num(s) ? ' · ' + pct(s, 0) : '') + '</span></div>';
    }).join('') + '<div class="rk-legend"><span><i style="background:rgba(63,216,255,.55)"></i>Weight</span><span><i style="background:#f3cd6b"></i>Risk share</span></div>';

    var maxS = Math.max.apply(null, (c.sectors || []).map(function (s) { return s.weight; }).concat([0.01]));
    f('sectors').className = 'rk-bars rk-bars--wide'; f('sectors').innerHTML = (c.sectors || []).map(function (s) {
      var cls = s.weight >= 0.4 && s.name !== 'Broad market funds' ? ' too' : s.weight >= 0.25 ? ' hot' : '';
      return '<div class="rk-bar"><span class="nm" style="font-family:inherit;font-weight:600">' + esc(s.name) + '</span><span class="tr"><span class="w' + cls + '" style="width:' + (s.weight / maxS * 100).toFixed(1) + '%"></span></span><span class="v"><b>' + pct(s.weight) + '</b></span></div>';
    }).join('') + (c.cash_weight ? '<div class="rk-bar"><span class="nm" style="font-family:inherit;font-weight:600">Cash</span><span class="tr"><span class="w" style="width:' + (c.cash_weight / maxS * 100).toFixed(1) + '%;background:rgba(43,245,160,.4)"></span></span><span class="v"><b>' + pct(c.cash_weight) + '</b></span></div>' : '');

    stressTable(d);
    matrix(m.correlation);
    overlap(d.overlap);
  }

  function stressTable(d) {
    var groups = { decline: 'Market declines', scenario: 'Scenarios (assumed)', history: 'Replays of real sell-offs' };
    set('stress-note', 'What each scenario would cost today, the time to get back to today\'s value at ' + d.recovery_pct + '% a year' +
      (d.has_plan ? ' with your Roadmap contributions, and how far it pushes your Millionaire Roadmap date.' : '. Set up the Millionaire Roadmap to see contributions and the goal-date effect.'));
    var last = '', html = '';
    (d.stress || []).forEach(function (r) {
      if (r.kind !== last) { html += '<tr class="grp"><td colspan="6">' + groups[r.kind] + '</td></tr>'; last = r.kind; }
      var rd = r.roadmap, delay = rd && num(rd.delay_months) ? (rd.delay_months <= 0 ? 'no change' : '+' + months(rd.delay_months)) : '—';
      html += '<tr><td><b>' + esc(r.name) + '</b><div class="rk-why">' + esc(r.why) + '</div></td>' +
        '<td><div class="rk-loss ' + (r.loss < 0 ? 'dn' : 'up') + '"><span>' + money(r.loss) + ' · ' + spct(r.loss_pct, 0) + '</span><span class="lb"><i style="width:' + Math.min(100, Math.abs(r.loss_pct) * 200).toFixed(0) + '%"></i></span></div></td>' +
        '<td>' + money(r.value_after) + '</td><td>' + (d.has_plan ? months(r.recovery_months) : '<span class="muted">—</span>') + '</td><td>' + months(r.recovery_months_no_contrib) + '</td>' +
        '<td>' + (rd ? '<span class="' + (rd.delay_months > 0 ? 'dn' : '') + '">' + delay + '</span><div class="rk-why">' + monthYear(rd.goal_date) + '</div>' : '<span class="muted">—</span>') + '</td></tr>';
    });
    f('stress').querySelector('tbody').innerHTML = html;
  }

  function color(v) {
    // −1 … 1 → green (independent) … amber … red (move together)
    var t = Math.max(0, Math.min(1, (v + 0.2) / 1.2));
    var h = 150 - 150 * t;
    return 'hsl(' + h.toFixed(0) + ' 80% ' + (55 + 10 * (1 - Math.abs(v))).toFixed(0) + '%)';
  }
  function matrix(cm) {
    var box = f('matrix');
    if (!cm || !cm.tickers || cm.tickers.length < 2) { box.innerHTML = '<p class="rk-empty">Needs two or more holdings with price history.</p>'; return; }
    var h = '<table><tr><th></th>' + cm.tickers.map(function (t) { return '<th>' + esc(t) + '</th>'; }).join('') + '</tr>';
    cm.tickers.forEach(function (t, i) {
      h += '<tr><th style="text-align:right">' + esc(t) + '</th>' + cm.matrix[i].map(function (v, j) {
        return i === j ? '<td style="background:rgba(255,255,255,.06);color:#6f86a0">—</td>' : '<td style="background:' + color(v) + '" title="' + esc(t) + ' vs ' + esc(cm.tickers[j]) + ': ' + v.toFixed(2) + '">' + v.toFixed(2) + '</td>';
      }).join('') + '</tr>';
    });
    box.innerHTML = h + '</table>';
  }
  function overlap(o) {
    var box = f('overlap');
    if (!o || !o.available) {
      box.innerHTML = '<p class="rk-empty">Fund holdings aren\'t loaded, so overlap can\'t be checked yet. Funds you own are counted as broad market above. Full ETF holdings need a data source (see the Apex audit costs).</p>';
      return;
    }
    if (!o.rows.length) { box.innerHTML = '<p class="rk-empty">No stock you own directly also sits inside your funds.</p>'; return; }
    box.innerHTML = '<div class="rk-table-wrap"><table class="rk-table"><thead><tr><th>Stock</th><th>Direct</th><th>Through funds</th><th>Combined</th></tr></thead><tbody>' +
      o.rows.map(function (r) { return '<tr><td><b>' + esc(r.ticker) + '</b></td><td>' + pct(r.direct) + '</td><td>' + pct(r.via_funds) + '</td><td><b>' + pct(r.combined) + '</b></td></tr>'; }).join('') + '</tbody></table></div>';
  }

  root.querySelector('[data-action=retry]').addEventListener('click', load);
  var rt = null;
  document.getElementById('rk-recovery').addEventListener('input', function () { clearTimeout(rt); rt = setTimeout(load, 500); });
  document.getElementById('rk-account').addEventListener('change', function () {
    var u = new URL(location.href);
    if (this.value) u.searchParams.set('p', this.value); else u.searchParams.delete('p');
    location.href = u.toString();
  });
  load();
})();
