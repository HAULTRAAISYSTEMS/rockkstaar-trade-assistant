/* Millionaire Roadmap page. Reads /api/wealth/roadmap (verified balances +
   saved plan), draws the progression chart, milestones, year table and the
   simulator. Projections are labelled hypothetical everywhere they appear. */
(function () {
  'use strict';
  var root = document.getElementById('roadmap');
  if (!root) return;
  var API = root.getAttribute('data-api'), SIM = root.getAttribute('data-sim');
  var account = root.getAttribute('data-account') || '';
  var data = null, lastW = 0;

  function $(sel, el) { return (el || root).querySelector(sel); }
  function f(name) { return root.querySelector('[data-f="' + name + '"]'); }
  function set(name, text) { var el = f(name); if (el) el.textContent = text == null ? '' : text; }
  function num(v) { return typeof v === 'number' && isFinite(v); }
  function money(v, d) {
    if (!num(v)) return '—';
    var neg = v < 0; v = Math.abs(v);
    return (neg ? '−$' : '$') + v.toLocaleString('en-US', { minimumFractionDigits: d || 0, maximumFractionDigits: d || 0 });
  }
  function compact(v) {
    if (!num(v)) return '—';
    var a = Math.abs(v), s = v < 0 ? '−$' : '$';
    if (a >= 1e9) return s + (a / 1e9).toFixed(a >= 1e10 ? 0 : 1) + 'B';
    if (a >= 1e6) return s + (a / 1e6).toFixed(a >= 1e7 ? 0 : (a % 1e6 ? 2 : 0)).replace(/\.?0+$/, '') + 'M';
    if (a >= 1e3) return s + Math.round(a / 1e3) + 'K';
    return s + Math.round(a);
  }
  function pct(v, d) { return num(v) ? (v >= 0 ? '+' : '−') + Math.abs(v).toFixed(d == null ? 1 : d) + '%' : '—'; }
  function plainPct(v, d) { return num(v) ? v.toFixed(d == null ? 1 : d) + '%' : '—'; }
  function monthYear(iso) {
    if (!iso) return '—';
    var p = iso.split('-');
    return new Date(+p[0], +p[1] - 1, 1).toLocaleString('en-US', { month: 'short', year: 'numeric' });
  }
  function longDate(iso) {
    if (!iso) return '—';
    var p = iso.split('-');
    return new Date(+p[0], +p[1] - 1, +p[2]).toLocaleString('en-US', { month: 'short', day: 'numeric', year: 'numeric' });
  }
  function yearsLeft(y) {
    if (!num(y)) return '';
    if (y <= 0) return 'reached';
    var yr = Math.floor(y), mo = Math.round((y - yr) * 12);
    if (mo === 12) { yr += 1; mo = 0; }
    return 'in ' + (yr ? yr + ' yr' + (yr > 1 ? 's' : '') : '') + (yr && mo ? ' ' : '') + (mo ? mo + ' mo' : '');
  }
  function esc(s) { return String(s == null ? '' : s).replace(/[&<>"']/g, function (c) { return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]; }); }

  function state(name) {
    root.querySelectorAll('[data-state]').forEach(function (el) { el.hidden = el.getAttribute('data-state') !== name; });
  }

  // ── data ──
  function load() {
    state('loading');
    fetch(API + (account ? '?p=' + encodeURIComponent(account) : ''), { credentials: 'same-origin', cache: 'no-store' })
      .then(function (r) { return r.json().then(function (j) { return { ok: r.ok, j: j }; }); })
      .then(function (res) {
        var d = res.j || {};
        if (!res.ok || d.ok === false) throw new Error(d.error || 'Portfolio data is unavailable right now.');
        data = d;
        $('[data-action=edit]').disabled = false;
        header(d);
        if (d.needs_setup) { state('setup'); return; }
        state('ready');
        render(d);
      })
      .catch(function (e) { set('error', e.message || 'Try again in a moment.'); state('error'); });
  }

  function header(d) {
    set('scope', d.account || 'All accounts');
    var src = f('source'), cls = 'is-est', label = 'No verified balance';
    if (d.value_source === 'schwab_live') { cls = 'is-live'; label = 'Schwab · live'; }
    else if (d.value_source === 'schwab_stored') {
      cls = 'is-stale';
      var as = (d.sync && d.sync.as_of && d.sync.as_of.length) ? d.sync.as_of[d.sync.as_of.length - 1] : '';
      label = 'Schwab · as of ' + (as ? longDate(as.slice(0, 10)) : 'last sync');
    } else if (d.value_source === 'ledger') { cls = 'is-live'; label = 'Ledger · verified'; }
    src.className = 'rmp-source ' + cls; src.textContent = label; src.hidden = false;
    var alert = f('alert'), w = (d.warnings || []).slice(0, 4);
    if (d.value_source === 'schwab_stored') w.unshift('Balances are from the last Schwab sync, not live. Refresh Schwab for today\'s numbers.');
    if (w.length) {
      alert.innerHTML = '<b>Some numbers are estimates.</b> Verified history is incomplete, so year-by-year actuals and milestone dates may be missing:<ul>' +
        w.map(function (x) { return '<li>' + esc(x) + '</li>'; }).join('') + '</ul>';
      alert.hidden = false;
    } else alert.hidden = true;
  }

  // ── render ──
  function render(d) {
    var plan = d.plan;
    set('goal', money(d.goal));
    var gp = num(d.goal_pct) ? d.goal_pct : 0;
    var ring = f('ring');
    requestAnimationFrame(function () { ring.style.setProperty('--p', Math.max(0.6, Math.min(100, gp)).toFixed(2)); });
    set('goal-pct', num(d.goal_pct) ? (d.goal_pct < 10 ? d.goal_pct.toFixed(1) : Math.round(d.goal_pct)) + '%' : '—');
    set('value', money(d.value));

    var st = f('status');
    if (!d.started) {
      var days = Math.round((new Date(plan.start_year, 0, 1) - new Date(d.today)) / 864e5);
      st.innerHTML = '<b class="is-pre">PLAN STARTS ' + plan.start_year + '</b><br>' + days + ' days to go · starting line ' + money(plan.start_balance) +
        (num(d.variance) ? ' · you\'re ' + (d.variance >= 0 ? money(d.variance) + ' over' : money(-d.variance) + ' short') : '');
    } else if (d.status) {
      st.innerHTML = '<b class="is-' + d.status + '">' + (d.status === 'ahead' ? 'AHEAD OF PLAN' : 'BEHIND PLAN') + '</b><br>' +
        money(Math.abs(d.variance)) + (d.status === 'ahead' ? ' above' : ' below') + ' where the plan has you today';
    } else st.textContent = 'Connect Schwab or add transactions to measure against the plan.';

    var fc = d.forecasts || {};
    set('fc-plan-label', 'Plan return ' + plainPct(plan.return_pct, 0));
    [['plan', fc.plan], ['pace', fc.pace], ['market', fc.market]].forEach(function (p) {
      var x = p[1] || {};
      if (p[0] === 'pace' && !num(x.return_pct)) { set('fc-pace', 'Not yet'); set('fc-pace-left', x.reason || ''); return; }
      set('fc-' + p[0], x.goal_date ? monthYear(x.goal_date) : (x.return_pct != null ? 'Beyond 60 yrs' : '—'));
      set('fc-' + p[0] + '-left', (p[0] === 'pace' && num(x.return_pct) ? plainPct(x.return_pct) + ' a year · ' : '') + yearsLeft(x.years_left));
    });

    kpis(d);
    chart(d);
    miles(d);
    table(d);
    versions(d);
    simDefaults(d);
  }

  function kpis(d) {
    var t = d.this_year || {}, plan = d.plan;
    set('k-value', money(d.value));
    set('k-value-note', d.value_source === 'schwab_live' ? 'Live from Schwab' : d.value_source === 'schwab_stored' ? 'Last Schwab sync' : d.value_source === 'ledger' ? 'From your ledger' : 'No verified balance');
    set('k-remaining', money(d.remaining));
    set('k-goal-pct', num(d.goal_pct) ? plainPct(d.goal_pct, 1) + ' of ' + compact(d.goal) + ' done' : '');
    set('k-expected', money(d.expected_now));
    var v = f('k-variance');
    v.className = num(d.variance) ? (d.variance >= 0 ? 'up' : 'dn') : '';
    v.textContent = num(d.variance) ? (d.variance >= 0 ? '▲ ' : '▼ ') + money(Math.abs(d.variance)) + (d.started ? (d.variance >= 0 ? ' ahead' : ' behind') : (d.variance >= 0 ? ' over the starting line' : ' to the starting line')) : '';
    set('k-contrib-label', 'Contributions ' + t.year);
    set('k-contrib', num(t.contributions) ? money(t.contributions) : '—');
    f('k-contrib-bar').style.width = num(t.contribution_pct) ? Math.min(100, t.contribution_pct) + '%' : '0';
    var left = num(t.contribution_target) && num(t.contributions) ? Math.max(0, t.contribution_target - t.contributions) : null;
    set('k-contrib-note', num(t.contribution_target) ? 'Target ' + money(t.contribution_target) + (num(left) ? ' · ' + money(left) + ' to go' : '') :
      (d.started ? 'Set a contribution goal' : 'Plan contributions start ' + plan.start_year));
    var r = f('k-return');
    r.textContent = num(t.return_pct) ? pct(t.return_pct) : '—';
    r.className = num(t.return_pct) ? (t.return_pct >= 0 ? 'up' : 'dn') : '';
    set('k-return-note', 'Target ' + plainPct(t.return_target_pct, 0) + (num(t.return_pct) ? '' : ' · needs verified history'));
    var p = f('k-profit');
    p.textContent = money(t.actual_profit);
    p.className = num(t.actual_profit) ? (t.actual_profit >= 0 ? 'up' : 'dn') : '';
    set('k-profit-note', num(t.required_profit) ? 'Plan needs ' + money(t.required_profit) + ' this year' : (d.started ? '' : 'Plan year one needs ' + money((d.table[0] || {}).required_profit)));
    set('k-target-end', money(num(t.target_end) ? t.target_end : (d.table[0] || {}).projected_end));
    set('k-target-end-note', num(t.target_end) ? 'Plan, Dec 31 ' + t.year : 'Plan, end of ' + plan.start_year);
    set('k-mwr', num(d.mwr_pct) ? pct(d.mwr_pct) : '—');
    set('k-mwr-note', num(d.twr_pct) ? 'Investment return (TWR) ' + pct(d.twr_pct) + ' a year' : 'Needs verified history');
  }

  // ── progression chart ──
  function parse(iso) { var p = iso.split('-'); return new Date(+p[0], +p[1] - 1, +(p[2] || 1)).getTime(); }
  var NS = 'http://www.w3.org/2000/svg';
  function chart(d) {
    var box = f('chart'); lastW = box.clientWidth;
    var W = Math.max(300, box.clientWidth || 900), H = W < 600 ? 280 : Math.min(440, Math.max(340, W * 0.42)), L = W < 600 ? 46 : 64, R = W < 600 ? 44 : 70, T = 16, B = 30;
    var base = (d.baseline && d.baseline.path) || [], fc = d.forecasts || {};
    var lines = [
      { cls: 'l-base', pts: base.map(function (p) { return [parse(p[0]), p[1]]; }) },
      { cls: 'l-market', pts: ((fc.market && fc.market.path) || []).map(function (p) { return [parse(p[0]), p[1]]; }) },
      { cls: 'l-pace', pts: ((fc.pace && fc.pace.path) || []).map(function (p) { return [parse(p[0]), p[1]]; }) },
      { cls: 'l-plan', pts: ((fc.plan && fc.plan.path) || []).map(function (p) { return [parse(p[0]), p[1]]; }) },
      { cls: 'l-actual', pts: (d.actual_path || []).map(function (p) { return [parse(p[0]), p[1]]; }) }
    ];
    var x0 = Infinity, goalEnds = [];
    lines.forEach(function (l) { if (l.pts.length) x0 = Math.min(x0, l.pts[0][0]); });
    [d.baseline && d.baseline.goal_date, fc.plan && fc.plan.goal_date].forEach(function (g) { if (g) goalEnds.push(parse(g)); });
    var today = parse(d.today);
    if (!isFinite(x0)) x0 = today;
    var x1 = goalEnds.length ? Math.max.apply(null, goalEnds) : today + 15 * 365.25 * 864e5;
    x1 = Math.min(x1 + 365.25 * 864e5, x0 + 40 * 365.25 * 864e5);
    var yMax = d.goal * 1.18;
    function X(t) { return L + (t - x0) / (x1 - x0) * (W - L - R); }
    function Y(v) { return T + (1 - Math.min(v, yMax) / yMax) * (H - T - B); }
    var svg = document.createElementNS(NS, 'svg');
    svg.setAttribute('viewBox', '0 0 ' + W + ' ' + H); svg.setAttribute('width', W); svg.setAttribute('height', H);
    var h = '<defs><linearGradient id="rmp-area" x1="0" x2="0" y1="0" y2="1"><stop offset="0" stop-color="#2bf5a0" stop-opacity=".28"/><stop offset="1" stop-color="#2bf5a0" stop-opacity="0"/></linearGradient></defs>';
    for (var i = 0; i <= 5; i++) {
      var v = yMax / 5 * i, y = Y(v);
      h += '<line class="grid" x1="' + L + '" x2="' + (W - R) + '" y1="' + y + '" y2="' + y + '"/><text class="ax" x="' + (L - 8) + '" y="' + (y + 4) + '" text-anchor="end">' + compact(v) + '</text>';
    }
    var y0 = new Date(x0).getFullYear(), y1 = new Date(x1).getFullYear(), step = Math.max(1, Math.ceil((y1 - y0) / 9));
    for (var yr = y0 + 1; yr <= y1; yr += step) {
      var tx = X(new Date(yr, 0, 1).getTime());
      h += '<text class="ax" x="' + tx + '" y="' + (H - 10) + '" text-anchor="middle">' + yr + '</text>';
    }
    // goal line + milestones on the right edge
    h += '<line class="goal-line" x1="' + L + '" x2="' + (W - R) + '" y1="' + Y(d.goal) + '" y2="' + Y(d.goal) + '"/>' +
         '<text class="goal-tag" x="' + (W - R + 6) + '" y="' + (Y(d.goal) + 4) + '">' + compact(d.goal) + '</text>';
    (d.milestones || []).forEach(function (m) {
      if (m.amount >= d.goal || m.amount > yMax || m.amount < yMax * 0.04) return;
      h += '<circle class="ms' + (m.achieved ? ' is-hit' : '') + '" cx="' + (W - R + 10) + '" cy="' + Y(m.amount) + '" r="4"><title>' + compact(m.amount) + '</title></circle>';
    });
    if (today >= x0 && today <= x1) {
      h += '<line class="today" x1="' + X(today) + '" x2="' + X(today) + '" y1="' + T + '" y2="' + (H - B) + '"/><text class="today-tag" x="' + (X(today) + 4) + '" y="' + (T + 10) + '">TODAY</text>';
    }
    function pathOf(pts) {
      var s = '';
      pts.forEach(function (p, k) { if (p[0] > x1) return; s += (s ? 'L' : 'M') + X(p[0]).toFixed(1) + ' ' + Y(p[1]).toFixed(1); });
      return s;
    }
    var act = lines[4].pts;
    if (act.length > 1) h += '<path class="a-actual" d="' + pathOf(act) + 'L' + X(act[act.length - 1][0]).toFixed(1) + ' ' + Y(0) + 'L' + X(act[0][0]).toFixed(1) + ' ' + Y(0) + 'Z"/>';
    lines.forEach(function (l) { if (l.pts.length > 1) h += '<path class="' + l.cls + ' draw" d="' + pathOf(l.pts) + '"/>'; });
    if (act.length === 1 || (act.length && num(d.value))) {
      var last = act.length ? act[act.length - 1] : [today, d.value];
      h += '<circle cx="' + X(last[0]) + '" cy="' + Y(last[1]) + '" r="5" fill="#2bf5a0" stroke="#fff" stroke-width="1.5"/>';
    }
    svg.innerHTML = h;
    box.innerHTML = '';
    box.appendChild(svg);
    // hover: what each line says at that month
    var tip = document.createElement('div'); tip.className = 'rmp-tip'; tip.hidden = true; box.appendChild(tip);
    function near(pts, t) { var best = null; for (var k = 0; k < pts.length; k++) { if (pts[k][0] <= t) best = pts[k]; else break; } return best; }
    box.onmousemove = function (e) {
      var r = box.getBoundingClientRect(), t = x0 + ((e.clientX - r.left) / r.width * W - L) / (W - L - R) * (x1 - x0);
      if (t < x0 || t > x1) { tip.hidden = true; return; }
      var b = near(lines[0].pts, t), p = near(lines[3].pts, t), a = near(lines[4].pts, t);
      tip.innerHTML = '<b>' + new Date(t).toLocaleString('en-US', { month: 'short', year: 'numeric' }) + '</b><br>' +
        (b ? 'Saved plan ' + compact(b[1]) + '<br>' : '') + (p && t >= today ? 'Forecast ' + compact(p[1]) + '<br>' : '') +
        (a && t <= today ? 'Your balance ' + compact(a[1]) : '');
      tip.style.left = (e.clientX - r.left) + 'px'; tip.style.top = (e.clientY - r.top) + 'px'; tip.hidden = false;
    };
    box.onmouseleave = function () { tip.hidden = true; };
  }

  // ── milestones ──
  function miles(d) {
    var ol = f('miles'), nextSet = false;
    ol.innerHTML = (d.milestones || []).map(function (m, i) {
      var hit = !!m.achieved, next = !hit && !nextSet; if (next) nextSet = true;
      var cls = 'rmp-mile' + (hit ? ' is-hit' : '') + (next ? ' is-next' : '') + (m.is_goal ? ' is-goal' : '');
      var when = hit ? 'Reached ' + longDate(m.achieved) + (m.source === 'snapshots' ? '' : '') :
        (m.estimate ? 'Est. ' + monthYear(m.estimate) : 'Beyond the forecast');
      return '<li class="' + cls + '" style="animation-delay:' + (i * 60) + 'ms"><span class="lk" aria-hidden="true">' + (hit ? '✓' : '🔒') + '</span>' +
        '<b>' + compact(m.amount) + '</b><div class="mbar"><i style="width:' + (num(m.progress_pct) ? m.progress_pct : 0) + '%"></i></div>' +
        '<small>' + esc(when) + '</small><small>' + (hit ? 'Achieved' : (num(m.remaining) ? money(m.remaining) + ' to go · ' + plainPct(m.progress_pct, 0) : '')) + '</small></li>';
    }).join('');
    var nx = ol.querySelector('.is-next');
    if (nx && ol.scrollWidth > ol.clientWidth) ol.scrollLeft = Math.max(0, nx.offsetLeft - 40);
  }

  // ── year table ──
  function cell(v, kind, est) {
    if (!num(v)) return '<td class="na">—</td>';
    var cls = est ? 'est' : (kind === 'signed' ? (v >= 0 ? 'up' : 'dn') : '');
    var txt = kind === 'pct' ? plainPct(v, 1) : kind === 'spct' ? pct(v) : kind === 'signed' ? (v >= 0 ? '+' : '') + money(v) : money(v);
    return '<td class="' + cls + '">' + txt + '</td>';
  }
  function table(d) {
    var body = f('table').querySelector('tbody');
    body.innerHTML = (d.table || []).map(function (r) {
      var reached = num(r.goal_pct) && r.goal_pct >= 100;
      return '<tr class="' + (r.current ? 'is-current' : '') + (reached ? ' is-goal' : '') + '">' +
        '<td>' + r.year + (r.current ? ' ◂' : '') + '</td>' +
        cell(r.complete || r.current ? (num(r.actual_start) ? r.actual_start : r.start) : r.start, '', !(r.complete || r.current) || !num(r.actual_start)) +
        cell(r.planned_contributions) + cell(r.actual_contributions) +
        cell(r.required_profit) + cell(r.actual_profit, 'signed') +
        cell(r.target_return_pct, 'pct') + cell(r.actual_return_pct, 'spct') +
        cell(r.projected_end) + cell(r.forecast_end, '', true) + cell(r.actual_end) +
        cell(r.variance, 'signed') +
        '<td>' + (num(r.goal_pct) ? '<span class="gp"><i style="width:' + Math.min(100, r.goal_pct) + '%"></i></span>' + plainPct(Math.min(r.goal_pct, 999), 0) : '—') + '</td></tr>';
    }).join('');
    var saved = d.baseline && d.baseline.saved_at;
    set('baseline-note', 'Baseline saved ' + (saved ? longDate(saved) : 'with this plan') + '. Italic gold = estimate; actuals come from verified history.');
  }
  function versions(d) {
    var list = (d.baselines || []).slice().reverse();
    f('versions').innerHTML = list.length ? list.map(function (b, i) {
      var p = b.plan || {};
      return '<li>' + longDate(b.saved_at) + (i === 0 ? ' · <b>current baseline</b>' : '') + ' — ' + money(p.start_balance) + ' start, ' +
        money(p.annual_contribution) + '/yr, ' + plainPct(p.return_pct, 0) + ' → ' + compact(p.goal) + ' by ' + monthYear(b.goal_date) +
        (b.note ? ' · ' + esc(b.note) : '') + '</li>';
    }).join('') : '<li>No saved versions yet.</li>';
  }

  // ── simulator ──
  var simReady = false;
  function simDefaults(d) {
    if (simReady) return;
    simReady = true;
    var form = f('sim-form'), plan = d.plan, n = { weekly: 52, biweekly: 26, monthly: 12, annual: 1 }[plan.frequency] || 12;
    form.start_balance.value = Math.round(num(d.value) && d.started ? d.value : plan.start_balance);
    form.amount.value = Math.round(plan.annual_contribution / n);
    form.frequency.value = plan.frequency;
    form.increase_pct.value = plan.contribution_increase_pct || 0;
    form.target.value = Math.round(plan.goal);
    var start = d.started ? d.today : plan.start_year + '-01-01';
    form.start_date.value = start;
    var by = d.baseline && d.baseline.goal_date ? +d.baseline.goal_date.slice(0, 4) : new Date().getFullYear() + 15;
    form.years.value = Math.min(60, Math.max(5, by - new Date().getFullYear() + 3));
    runSim();
  }
  function moneyIn(v) { return parseFloat(String(v).replace(/[$,\s]/g, '')); }
  var lastSim = null;
  var COLORS = ['#3fd8ff', '#7c9bff', '#bb85ff', '#2bf5a0', '#9effd0', '#f3cd6b', '#ff9f43', '#ff6b81'];
  function runSim(e) {
    if (e) e.preventDefault();
    var form = f('sim-form'), n = { weekly: 52, biweekly: 26, monthly: 12, annual: 1 }[form.frequency.value] || 12;
    var presets = Array.prototype.map.call(form.querySelectorAll('input[name=preset]:checked'), function (c) { return c.value; });
    var body = { start_balance: moneyIn(form.start_balance.value), annual_contribution: moneyIn(form.amount.value) * n,
      frequency: form.frequency.value, increase_pct: parseFloat(form.increase_pct.value) || 0, years: parseInt(form.years.value, 10),
      target: moneyIn(form.target.value), start_date: form.start_date.value, presets: presets };
    var c = parseFloat(form.custom_return.value); if (isFinite(c)) body.custom_return = c;
    fetch(SIM, { method: 'POST', credentials: 'same-origin', headers: { 'Content-Type': 'application/json', 'X-CSRFToken': csrf() }, body: JSON.stringify(body) })
      .then(function (r) { return r.json(); })
      .then(function (j) {
        if (!j.ok) { f('sim-table').querySelector('tbody').innerHTML = '<tr><td colspan="6">' + esc(j.error || 'Check the inputs.') + '</td></tr>'; return; }
        simChart(j.scenarios, body.target);
        f('sim-table').querySelector('tbody').innerHTML = j.scenarios.map(function (s, i) {
          return '<tr><td><i class="sw" style="background:' + COLORS[i % COLORS.length] + ';margin:0 8px 0 0"></i>' + esc(s.label) + '</td><td>' + plainPct(s.return_pct, 0) +
            '</td><td>' + (s.goal_date ? monthYear(s.goal_date) : 'Not within ' + body.years + ' yrs') + '</td><td>' + money(s.total_contributions + body.start_balance) +
            '</td><td class="' + (s.growth >= 0 ? 'up' : 'dn') + '">' + money(s.growth) + '</td><td>' + money(s.end_balance) + '</td></tr>';
        }).join('');
      }).catch(function () {});
  }
  function simChart(rows, target) {
    var box = f('sim-chart'), W = Math.max(300, box.clientWidth || 900), H = W < 600 ? 240 : 320, L = W < 600 ? 46 : 64, R = 16, T = 12, B = 28;
    var years = rows.length ? rows[0].yearly.map(function (p) { return p[0]; }) : [];
    if (!years.length) { box.innerHTML = ''; return; }
    var yMax = Math.max(target * 1.1, Math.max.apply(null, rows.map(function (r) { return Math.max.apply(null, r.yearly.map(function (p) { return p[1]; })); })));
    var x0 = years[0], x1 = years[years.length - 1];
    function X(y) { return L + (x1 === x0 ? 0 : (y - x0) / (x1 - x0)) * (W - L - R); }
    function Y(v) { return T + (1 - v / yMax) * (H - T - B); }
    var h = '';
    for (var i = 0; i <= 4; i++) { var v = yMax / 4 * i; h += '<line class="grid" x1="' + L + '" x2="' + (W - R) + '" y1="' + Y(v) + '" y2="' + Y(v) + '"/><text class="ax" x="' + (L - 8) + '" y="' + (Y(v) + 4) + '" text-anchor="end">' + compact(v) + '</text>'; }
    var step = Math.max(1, Math.ceil(years.length / 10));
    years.forEach(function (y, k) { if (k % step === 0) h += '<text class="ax" x="' + X(y) + '" y="' + (H - 8) + '" text-anchor="middle">' + y + '</text>'; });
    h += '<line class="goal-line" x1="' + L + '" x2="' + (W - R) + '" y1="' + Y(target) + '" y2="' + Y(target) + '"/><text class="goal-tag" x="' + (L + 6) + '" y="' + (Y(target) - 6) + '">TARGET ' + compact(target) + '</text>';
    rows.forEach(function (r, k) {
      var d = r.yearly.map(function (p, j) { return (j ? 'L' : 'M') + X(p[0]).toFixed(1) + ' ' + Y(p[1]).toFixed(1); }).join('');
      h += '<path class="draw" style="stroke:' + COLORS[k % COLORS.length] + '" d="' + d + '"/>';
    });
    box.innerHTML = '<svg viewBox="0 0 ' + W + ' ' + H + '" width="' + W + '" height="' + H + '">' + h + '</svg>';
    lastSim = [rows, target];
  }
  function csrf() { var m = document.querySelector('meta[name=csrf-token]'); return m ? m.getAttribute('content') : ''; }

  // ── plan editor ──
  var dialog = f('dialog'), pform = f('plan-form');
  function openEditor() {
    var p = (data && (data.plan || data.suggestion)) || {};
    ['start_balance', 'start_year', 'annual_contribution', 'contribution_increase_pct', 'return_pct', 'goal', 'core_count', 'preferred_cost'].forEach(function (k) {
      pform[k].value = p[k] == null ? '' : p[k];
    });
    pform.frequency.value = p.frequency || 'monthly';
    pform.note.value = '';
    set('plan-error', '');
    preview();
    if (dialog.showModal) dialog.showModal(); else dialog.setAttribute('open', '');
  }
  var pv = null;
  function planBody() {
    var p = {};
    ['start_balance', 'annual_contribution', 'contribution_increase_pct', 'return_pct', 'goal', 'preferred_cost'].forEach(function (k) {
      var v = moneyIn(pform[k].value); p[k] = isFinite(v) ? v : null;
    });
    p.start_year = parseInt(pform.start_year.value, 10); p.core_count = parseInt(pform.core_count.value, 10) || 0;
    p.frequency = pform.frequency.value;
    return p;
  }
  function preview() {
    clearTimeout(pv);
    pv = setTimeout(function () {
      var p = planBody(), n = { weekly: 52, biweekly: 26, monthly: 12, annual: 1 }[p.frequency] || 12;
      set('per-month', isFinite(p.annual_contribution) ? money(p.annual_contribution / n, 0) + ' per ' + { weekly: 'week', biweekly: 'two weeks', monthly: 'month', annual: 'year' }[p.frequency] : '');
      if (!isFinite(p.start_balance) || !isFinite(p.annual_contribution) || !isFinite(p.return_pct) || !isFinite(p.goal) || !p.start_year) { set('preview', ''); return; }
      fetch(SIM, { method: 'POST', credentials: 'same-origin', headers: { 'Content-Type': 'application/json', 'X-CSRFToken': csrf() },
        body: JSON.stringify({ start_balance: p.start_balance, annual_contribution: p.annual_contribution, frequency: p.frequency,
          increase_pct: p.contribution_increase_pct || 0, years: 60, target: p.goal, start_date: p.start_year + '-01-01', presets: [], custom_return: p.return_pct }) })
        .then(function (r) { return r.json(); }).then(function (j) {
          if (!j.ok || !j.scenarios.length) { set('preview', ''); return; }
          var s = j.scenarios[0];
          // the simulator starts compounding today; the plan starts Jan 1 of its year, so this is a close preview
          set('preview', s.goal_date ? 'At ' + plainPct(p.return_pct, 0) + ' a year this plan reaches ' + compact(p.goal) + ' around ' + monthYear(s.goal_date) + '. At the market average of 10% it would take longer — check the simulator.' :
            'At ' + plainPct(p.return_pct, 0) + ' this plan doesn\'t reach ' + compact(p.goal) + ' within 60 years.');
        }).catch(function () {});
    }, 350);
  }
  pform.addEventListener('input', preview);
  pform.addEventListener('submit', function (e) {
    e.preventDefault();
    set('plan-error', '');
    fetch(API, { method: 'PUT', credentials: 'same-origin', headers: { 'Content-Type': 'application/json', 'X-CSRFToken': csrf() },
      body: JSON.stringify({ plan: planBody(), note: pform.note.value, sync_goals: pform.sync_goals.checked }) })
      .then(function (r) { return r.json().then(function (j) { return { ok: r.ok, j: j }; }); })
      .then(function (res) {
        if (!res.ok || !res.j.ok) { set('plan-error', (res.j && res.j.error) || 'Couldn\'t save the plan.'); return; }
        dialog.close ? dialog.close() : dialog.removeAttribute('open');
        simReady = false;
        load();
      }).catch(function () { set('plan-error', 'Couldn\'t reach the server. Try again.'); });
  });
  dialog.querySelector('[data-close]').addEventListener('click', function () { dialog.close ? dialog.close() : dialog.removeAttribute('open'); });
  root.querySelectorAll('[data-action=edit]').forEach(function (b) { b.addEventListener('click', openEditor); });
  $('[data-action=retry]').addEventListener('click', load);
  f('sim-form').addEventListener('submit', runSim);
  f('sim-form').addEventListener('change', function (e) { if (e.target.name === 'preset') runSim(); });
  document.getElementById('rmp-account').addEventListener('change', function () {
    var u = new URL(location.href);
    if (this.value) u.searchParams.set('p', this.value); else u.searchParams.delete('p');
    location.href = u.toString();
  });
  var rz = null;
  window.addEventListener('resize', function () {
    clearTimeout(rz);
    rz = setTimeout(function () {
      var w = f('chart').clientWidth;
      if (Math.abs(w - lastW) < 40) return;
      lastW = w;
      if (data && !data.needs_setup) chart(data);
      if (lastSim) simChart(lastSim[0], lastSim[1]);
    }, 200);
  });
  load();
})();
