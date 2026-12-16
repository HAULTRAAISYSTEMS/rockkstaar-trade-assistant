/* Long-term buy decision card on the Thesis page. */
(function () {
  'use strict';
  var slot = document.getElementById('bd-slot');
  if (!slot) return;
  var url = '/api/thesis/decision/' + encodeURIComponent(slot.getAttribute('data-ticker'));
  var csrf = (document.querySelector('meta[name="csrf-token"]') || {}).content;
  var peersHtml = null;
  function loadPeers() {
    var box = slot.querySelector('[data-bd-peers]');
    if (!box) return;
    if (peersHtml) { box.innerHTML = peersHtml; return; }
    fetch(url + '/peers', {credentials: 'same-origin', headers: {Accept: 'application/json'}})
      .then(function (r) { return r.json(); })
      .then(function (d) {
        var b = slot.querySelector('[data-bd-peers]');
        if (!b) return;
        if (d && d.ok) { peersHtml = d.html; b.innerHTML = d.html; } else { b.remove(); }
      })
      .catch(function () { var b = slot.querySelector('[data-bd-peers]'); if (b) b.remove(); });
  }
  document.addEventListener('thesis:history', loadPeers);
  function earningsCase(box, reset) {
    var fields = {}, valid = true;
    box.querySelectorAll('[data-v8-field]').forEach(function (el) {
      if (reset) el.value = el.defaultValue;
      if (!el.validity.valid || !Number.isFinite(el.valueAsNumber)) valid = false;
      fields[el.dataset.v8Field] = el.valueAsNumber;
    });
    var output = box.querySelector('output');
    if (!valid) {
      output.textContent = 'Enter valid assumptions in all five fields.';
      return;
    }
    var earnings = Number(box.dataset.sales) * Math.pow(1 + fields.growth / 100, 5) * fields.margin / 100;
    var exit = earnings / fields.shares * fields.pe;
    var present = exit / Math.pow(1 + fields.rate / 100, 5);
    output.textContent = 'Year-five profit ' + fmtUsd(earnings) + 'B · Exit price ' + fmtUsd(exit)
      + ' · Present value ' + fmtUsd(present) + ' at ' + fields.rate + '% annual return';
  }
  slot.addEventListener('input', function (e) {
    if (e.target.matches('[data-v8-field]')) earningsCase(e.target.closest('[data-v8-case]'), false);
  });
  slot.addEventListener('click', function (e) {
    if (e.target.matches('[data-v8-reset]')) earningsCase(e.target.closest('[data-v8-case]'), true);
  });
  function updateWeights(box, reset) {
    var total = 0, value = 0, valid = true;
    box.querySelectorAll('[data-ve-value]').forEach(function (el) {
      if (reset) el.value = el.defaultValue;
      var w = el.valueAsNumber;
      if (!Number.isFinite(w) || w < 0 || w > 100) valid = false;
      total += w;
      value += Number(el.dataset.veValue) * w / 100;
    });
    box.querySelector('output').textContent = valid && Math.abs(total - 100) < 1e-7
      ? 'Your weighted value ' + fmtUsd(value)
      : 'Enter three percentages from 0 to 100 that total 100%.';
  }
  slot.addEventListener('input', function (e) {
    if (e.target.matches('[data-ve-value]')) updateWeights(e.target.closest('[data-ve-cases]'), false);
  });
  slot.addEventListener('click', function (e) {
    if (e.target.matches('[data-ve-reset]')) updateWeights(e.target.closest('[data-ve-cases]'), true);
  });

  var attempt = 0, buildTimer = null, revision = 0;
  function show(d) {
    var methods = document.getElementById('vm-slot');
    if (methods) methods.innerHTML = (d && d.ok && d.methods_html) || '<p class="vz-note">Methods unavailable for this valuation.</p>';
    slot.innerHTML = d.html;
    peersHtml = null;
    if (document.querySelector('.tw[data-view="history"]')) loadPeers();
    clearTimeout(buildTimer);
    if (slot.querySelector('[data-bd-building]')) {
      // First visit: the model is being built from SEC filings. Check again shortly.
      buildTimer = setTimeout(function () { attempt += 1; load(); }, 10000);
    }
  }
  function failed(request, status, saving) {
    if (request !== revision) return;
    var auth = status === 401 || status === 403;
    var methods = document.getElementById('vm-slot');
    if (methods) methods.textContent = 'Methods unavailable for this valuation.';
    // Never leave old buy targets or alerts active after an unsuccessful refresh.
    slot.innerHTML = '<section class="tw-panel"><div class="tw-verdict"><h2>Valuation unavailable</h2><p></p>' +
      '<p class="bdx-rebuild"><button type="button" class="bdx-btn" data-retry>Try again</button></p></div></section>';
    var message = slot.querySelector('p');
    message.textContent = auth ? 'Reload the page and sign in again to view this valuation.'
      : saving ? 'Could not confirm your saved return goal. Reload the valuation to check it.'
      : 'The full valuation did not load. Entry prices are withheld.';
    var retry = slot.querySelector('[data-retry]');
    if (auth) retry.textContent = 'Reload page';
    retry.addEventListener('click', function () {
      if (auth) { window.location.reload(); return; }
      retry.disabled = true;
      attempt = 0;
      load();
    });
    if (auth || saving || status === 429) return;
    // The existing Dollar Value API reads the same model without rendering
    // Model Lab, history or comparison tables. Never reuse its entry controls.
    var ticker = slot.getAttribute('data-ticker');
    var actions = retry.parentNode;
    actions.insertAdjacentHTML('beforeend', '<button type="button" class="bdx-btn" data-bd-rebuild>Rebuild from SEC filings now</button><small data-bd-rebuild-msg></small>');
    fetch('/api/wealth/intrinsic/' + encodeURIComponent(ticker) + '/dollar-value',
      {credentials: 'same-origin', cache: 'no-store', headers: {Accept: 'application/json'}})
      .then(function (r) { return r.ok ? r.json() : null; })
      .then(function (v) {
        if (request !== revision || !v || !v.ok || !v.financial_current || v.estimate_source ||
            v.hypothetical || !v.financials_as_of || !Number.isFinite(v.value) || v.value <= 0) return;
        slot.querySelector('h2').textContent = ticker + ' · Research only';
        message.textContent = 'Saved estimate ' + fmtUsd(v.value) + ' per share · Financials through ' +
          v.financials_as_of + '. The full review is unavailable. Entry prices are withheld.';
      })
      .catch(function () { /* Keep the retry and filing rebuild controls. */ });
  }
  function load(opts, retried) {
    var request = ++revision;
    clearTimeout(buildTimer);
    var status = 0;
    return fetch(url + (opts ? '' : '?attempt=' + attempt), Object.assign({credentials: 'same-origin', cache: 'no-store', headers: {Accept: 'application/json'}}, opts || {}))
      .then(function (r) {
        status = r.status;
        if (status >= 400) return null;
        return r.json();
      })
      .catch(function () { return null; })
      .then(function (d) {
        if (request !== revision) return;
        if (d && d.ok && d.html) { show(d); return; }
        // A cold provider or a dropped connection may recover on one GET.
        // Never replay a settings write or retry an authentication failure.
        if (!opts && !retried && (!status || status >= 500 || status === 200)) {
          slot.textContent = 'Rechecking the valuation…';
          buildTimer = setTimeout(function () { if (request === revision) load(null, true); }, 1500);
          return;
        }
        failed(request, status, !!opts);
      });
  }
  slot.addEventListener('submit', function (e) {
    var form = e.target.closest('[data-bd-hurdle]');
    if (!form) return;
    e.preventDefault();
    var h = parseFloat(form.querySelector('input').value);
    var headers = {'Content-Type': 'application/json', Accept: 'application/json'};
    if (csrf) headers['X-CSRFToken'] = csrf;
    load({method: 'POST', headers: headers, body: JSON.stringify({hurdle: h})});
  });
  slot.addEventListener('click', function (e) {
    var rb = e.target.closest('[data-bd-rebuild]');
    if (!rb) return;
    var note = slot.querySelector('[data-bd-rebuild-msg]');
    var headers = {Accept: 'application/json'};
    if (csrf) headers['X-CSRFToken'] = csrf;
    rb.disabled = true;
    if (note) note.textContent = 'Reading the SEC filings…';
    fetch(url + '/rebuild', {method: 'POST', credentials: 'same-origin', headers: headers})
      .then(function (r) { return r.json(); })
      .then(function (d) {
        if (!d.ok) { if (note) note.textContent = d.error || 'Rebuild failed.'; rb.disabled = false; return; }
        attempt = 0;
        load();
      })
      .catch(function () { if (note) note.textContent = 'Rebuild failed — try again in a minute.'; rb.disabled = false; });
  });
  slot.addEventListener('click', function (e) {
    var btn = e.target.closest('[data-bd-alert]');
    if (!btn) return;
    var msg = slot.querySelector('[data-bd-alert-msg]');
    var headers = {'Content-Type': 'application/json', Accept: 'application/json'};
    if (csrf) headers['X-CSRFToken'] = csrf;
    btn.disabled = true;
    fetch(url + '/alert', {method: 'POST', credentials: 'same-origin', headers: headers,
      body: JSON.stringify({expected_price: parseFloat(btn.getAttribute('data-bd-alert'))})})
      .then(function (r) { return r.json(); })
      .then(function (d) {
        if (msg) msg.textContent = d.ok ? 'Alert set at $' + d.price.toFixed(2) + '. Manage it in Watchlists.' : (d.error || 'Could not set the alert.');
        if (!d.ok) btn.disabled = false;
      })
      .catch(function () { if (msg) msg.textContent = 'Could not set the alert.'; btn.disabled = false; });
  });
  var caseTimer = null;
  function fmtPct(v) { return v == null ? '—' : (v * 100).toFixed(1) + '%'; }
  function fmtUsd(v) { return v == null ? '—' : '$' + Number(v).toLocaleString(undefined, {minimumFractionDigits: 2, maximumFractionDigits: 2}); }
  function runCase(box) {
    var body = {};
    box.querySelectorAll('input[type=range]').forEach(function (r) { body[r.name] = parseFloat(r.value); });
    var headers = {'Content-Type': 'application/json', Accept: 'application/json'};
    if (csrf) headers['X-CSRFToken'] = csrf;
    var msg = box.querySelector('[data-case-msg]');
    fetch(url + '/case', {method: 'POST', credentials: 'same-origin', headers: headers, body: JSON.stringify(body)})
      .then(function (r) { return r.json(); })
      .then(function (d) {
        if (!d.ok) { if (msg) msg.textContent = d.error || 'Could not run your case.'; return; }
        if (msg) msg.textContent = '';
        var m = d.mine || {};
        var set = function (k, txt) { var el = box.querySelector('[data-k="' + k + '"]'); if (el) el.textContent = txt; };
        set('verdict_label', m.verdict_label || '—');
        set('central', fmtUsd(m.central));
        set('cents_central', m.cents_central == null ? '—' : Math.round(m.cents_central) + '¢');
        set('expected', fmtPct(m.expected));
        set('buy_below', m.live ? fmtUsd(m.buy_below) : '—');
        box.classList.toggle('is-live', !!m.live);
      })
      .catch(function () { if (msg) msg.textContent = 'Could not run your case.'; });
  }
  slot.addEventListener('input', function (e) {
    var r = e.target.closest('[data-bd-case] input[type=range]');
    if (!r) return;
    var box = r.closest('[data-bd-case]');
    var out = box.querySelector('[data-out="' + r.name + '"]');
    if (out) out.textContent = parseFloat(r.value).toFixed(1) + '%';
    clearTimeout(caseTimer);
    caseTimer = setTimeout(function () { runCase(box); }, 250);
  });
  slot.addEventListener('click', function (e) {
    var b = e.target.closest('[data-case-reset]');
    if (!b) return;
    var box = b.closest('[data-bd-case]');
    box.querySelectorAll('input[type=range]').forEach(function (r) {
      r.value = r.getAttribute('data-model');
      var out = box.querySelector('[data-out="' + r.name + '"]');
      if (out) out.textContent = parseFloat(r.value).toFixed(1) + '%';
    });
    runCase(box);
  });

  /* ── Future fair value projection: sliders, chart and table. The server computes every number. ── */
  var pjUrl = '/api/thesis/projection/' + encodeURIComponent(slot.getAttribute('data-ticker'));
  function esc(t) { return String(t == null ? '' : t).replace(/[&<>"']/g, function (c) { return {'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[c]; }); }
  function big(v) {
    if (v == null) return '—';
    var a = Math.abs(v), sign = v < 0 ? '−' : '';
    if (a >= 1e12) return sign + '$' + (a / 1e12).toFixed(2) + 'T';
    if (a >= 1e9) return sign + '$' + (a / 1e9).toFixed(1) + 'B';
    if (a >= 1e6) return sign + '$' + (a / 1e6).toFixed(0) + 'M';
    return sign + '$' + a.toFixed(0);
  }
  function shares(v) { return v == null ? '—' : v >= 1e9 ? (v / 1e9).toFixed(2) + 'B' : (v / 1e6).toFixed(0) + 'M'; }
  var PJ_CONTROLS = [
    {k: 'growth', label: 'Starting growth', min: -10, max: 50, step: 0.5, unit: '%', get: function (d) { return (d.assumptions.growth || 0) * 100; }},
    {k: 'margin', label: 'Long-run margin', min: 0, max: 60, step: 0.5, unit: '%', get: function (d) { return d.assumptions.margin == null ? null : d.assumptions.margin * 100; }},
    {k: 'terminal_multiple', label: 'Terminal multiple', min: 3, max: 60, step: 0.5, unit: '×', get: function (d) { return d.terminal_multiple; }},
    {k: 'required_return', label: 'Required return', min: 5, max: 40, step: 0.5, unit: '%', get: function (d) { return d.required_return * 100; }},
    {k: 'margin_of_safety', label: 'Margin of safety', min: 0, max: 60, step: 1, unit: '%', get: function (d) { return d.margin_of_safety * 100; }}
  ];
  function chartSvg(d) {
    var rows = d.rows, W = 640, H = 220, L = 46, R = 12, T = 12, B = 26;
    var series = [
      {key: 'fair_value', cls: 'pj-fair', label: 'Fair value'},
      {key: 'discounted_buy', cls: 'pj-disc', label: 'Discounted buy'},
      {key: 'entry_target', cls: 'pj-entry', label: d.required_return * 100 + '% entry'}
    ];
    if (d.research) series = series.slice(0, 1);
    var vals = [];
    rows.forEach(function (r) { series.forEach(function (s) { if (r[s.key] != null) vals.push(r[s.key]); }); });
    if (d.price) vals.push(d.price);
    var max = Math.max.apply(null, vals) * 1.08, min = 0;
    var x = function (i) { return L + (W - L - R) * i / (rows.length - 1); };
    var y = function (v) { return T + (H - T - B) * (1 - (v - min) / (max - min)); };
    var out = '<svg viewBox="0 0 ' + W + ' ' + H + '" class="pj-chart" role="img" aria-label="Projected fair value, discounted buy price and entry price by year">';
    for (var g = 0; g <= 4; g++) {
      var gv = max * g / 4;
      out += '<line class="pj-grid" x1="' + L + '" x2="' + (W - R) + '" y1="' + y(gv) + '" y2="' + y(gv) + '"/><text class="pj-axis" x="' + (L - 6) + '" y="' + (y(gv) + 3) + '" text-anchor="end">$' + (gv >= 100 ? gv.toFixed(0) : gv.toFixed(1)) + '</text>';
    }
    rows.forEach(function (r, i) { if (i % 2 === 0) out += '<text class="pj-axis" x="' + x(i) + '" y="' + (H - 8) + '" text-anchor="middle">' + (i === 0 ? 'Now' : 'Y' + i) + '</text>'; });
    if (d.price) out += '<line class="pj-price" x1="' + L + '" x2="' + (W - R) + '" y1="' + y(d.price) + '" y2="' + y(d.price) + '"/><text class="pj-axis pj-price-t" x="' + (W - R) + '" y="' + (y(d.price) - 4) + '" text-anchor="end">price $' + d.price.toFixed(2) + '</text>';
    series.forEach(function (s) {
      var pts = [];
      rows.forEach(function (r, i) { if (r[s.key] != null) pts.push(x(i).toFixed(1) + ',' + y(r[s.key]).toFixed(1)); });
      if (pts.length > 1) out += '<polyline class="' + s.cls + '" points="' + pts.join(' ') + '"/>';
    });
    if (d.research) return out + '</svg><p class="pj-legend"><i class="pj-fair"></i>Fair value <i class="pj-price"></i>Price today</p>';
    return out + '</svg><p class="pj-legend"><i class="pj-fair"></i>Fair value <i class="pj-disc"></i>Discounted buy <i class="pj-entry"></i>' + (d.required_return * 100).toFixed(0) + '% entry <i class="pj-price"></i>Price today</p>';
  }
  function renderProjection(box, d, keep) {
    var body = box.querySelector('[data-pj-body]');
    if (!d.available) { body.innerHTML = '<p class="bdx-note">' + esc(d.reason || 'The projection is unavailable.') + '</p>'; return; }
    d.research = box.dataset.research === '1';
    var r5 = d.returns && d.returns['5'], r10 = d.returns && d.returns['10'];
    var html = '';
    if (!keep) {
      html += '<div class="pj-controls"><label class="pj-scn"><span>Case</span><select name="scenario">' +
        ['bear', 'base', 'bull'].map(function (c) { return '<option value="' + c + '"' + (c === d.scenario ? ' selected' : '') + '>' + c.charAt(0).toUpperCase() + c.slice(1) + '</option>'; }).join('') + '</select></label>';
      PJ_CONTROLS.forEach(function (c) {
        if (d.research && (c.k === 'required_return' || c.k === 'margin_of_safety')) return;
        var v = c.get(d);
        if (v == null) return;
        html += '<label><span>' + c.label + ' <output data-pj-out="' + c.k + '">' + v.toFixed(1) + c.unit + '</output></span><input type="range" name="' + c.k + '" min="' + c.min + '" max="' + c.max + '" step="' + c.step + '" value="' + v.toFixed(1) + '" data-default="' + v.toFixed(1) + '"></label>';
      });
      html += '<button type="button" data-pj-reset>Reset to model</button></div><div data-pj-result></div>';
      body.innerHTML = html;
    }
    var res = body.querySelector('[data-pj-result]');
    var tbl = '<div class="hm-wrap" tabindex="0" role="region" aria-label="Ten-year projection"><table class="hm-table bdx-table pj-table"><thead><tr><th scope="col">Year</th><th scope="col">Revenue</th><th scope="col">Earnings</th><th scope="col">Free cash flow</th><th scope="col">EPS</th><th scope="col">Shares</th><th scope="col">Fair value</th>' +
      (d.research ? '' : '<th scope="col">Discounted buy</th><th scope="col">' + (d.required_return * 100).toFixed(0) + '% entry</th>') + '</tr></thead><tbody>';
    d.rows.forEach(function (r) {
      tbl += '<tr><th scope="row">' + (r.year === 0 ? 'Now' : r.year) + '</th><td>' + big(r.revenue) + '</td><td>' + big(r.earnings) + '</td><td>' + big(r.fcf) + '</td><td>' + fmtUsd(r.eps) + '</td><td>' + shares(r.shares) + '</td><td><b>' + fmtUsd(r.fair_value) + '</b></td>' + (d.research ? '' : '<td>' + fmtUsd(r.discounted_buy) + '</td><td>' + fmtUsd(r.entry_target) + '</td>') + '</tr>';
    });
    tbl += '</tbody></table></div>';
    var sum = d.research ? '<p class="bdx-note">Research scenario · fair value ' + fmtUsd(d.fair_value) + ' · entry prices withheld</p>' :
      '<div class="bdx-facts pj-sum"><div><span>Fair value now</span><b>' + fmtUsd(d.fair_value) + '</b><small>' + (d.adjusted ? 'your settings · saved model ' + fmtUsd(d.saved_value) : (d.components && d.components.length > 1 ? 'blended model' : 'the saved model')) + '</small></div>' +
      '<div><span>Discounted buy</span><b>' + fmtUsd(d.discounted_buy) + '</b><small>' + (d.margin_of_safety * 100).toFixed(0) + '% margin of safety</small></div>' +
      '<div><span>Expected return</span><b>' + fmtPct(r5 && r5.expected) + '</b><small>5 yrs · ' + fmtPct(r10 && r10.expected) + ' over 10</small></div>' +
      '<div><span>' + (d.required_return * 100).toFixed(0) + '% entry price</span><b>' + fmtUsd(d.entry && d.entry.required) + '</b><small>' + (d.entry && d.entry.required ? '' : 'no price clears it under the strict test') + '</small></div></div>';
    res.innerHTML = sum + chartSvg(d) + tbl + '<ul class="pj-notes">' + d.notes.map(function (n) { return '<li>' + esc(n) + '</li>'; }).join('') +
      '<li>Terminal multiple ' + (d.terminal_multiple ? d.terminal_multiple.toFixed(1) + '× free cash flow' : 'does not apply to this model') + ' · discount rate ' + (d.discount * 100).toFixed(1) + '% · dilution ' + (d.dilution * 100).toFixed(1) + '% a year.</li></ul>';
  }
  var pjTimer = null;
  function runProjection(box, replace) {
    var body = {}, c = box.querySelector('.pj-controls');
    if (c) {
      body.scenario = c.querySelector('[name=scenario]').value;
      c.querySelectorAll('input[type=range]').forEach(function (r) {
        if (replace || r.value !== r.getAttribute('data-default')) body[r.name] = parseFloat(r.value);
      });
    }
    var headers = {'Content-Type': 'application/json', Accept: 'application/json'};
    if (csrf) headers['X-CSRFToken'] = csrf;
    return fetch(pjUrl, {method: 'POST', credentials: 'same-origin', headers: headers, body: JSON.stringify(body)})
      .then(function (r) { return r.json(); })
      .then(function (d) {
        var msg = box.querySelector('.pj-msg');
        if (!d.ok) { if (msg) msg.textContent = d.error || 'Could not run that projection.'; else box.querySelector('[data-pj-body]').innerHTML = '<p class="bdx-note">' + esc(d.error || 'Projection unavailable.') + '</p>'; return; }
        if (msg) msg.textContent = '';
        renderProjection(box, d, !!c);
      })
      .catch(function () { var b = box.querySelector('[data-pj-body]'); if (b && !b.querySelector('.pj-controls')) b.innerHTML = '<p class="bdx-note">Projection unavailable right now.</p>'; });
  }
  slot.addEventListener('toggle', function (e) {
    var box = e.target;
    if (!box.matches || !box.matches('[data-bd-projection]') || !box.open || box.getAttribute('data-pj-loaded')) return;
    box.setAttribute('data-pj-loaded', '1');
    fetch(pjUrl, {credentials: 'same-origin', headers: {Accept: 'application/json'}})
      .then(function (r) { return r.json(); })
      .then(function (d) {
        if (!d.ok) { box.querySelector('[data-pj-body]').innerHTML = '<p class="bdx-note">' + esc(d.error || 'Projection unavailable.') + '</p>'; return; }
        renderProjection(box, d, false);
        var c = box.querySelector('.pj-controls');
        if (c) c.insertAdjacentHTML('beforeend', '<output class="pj-msg" aria-live="polite"></output>');
      })
      .catch(function () { box.removeAttribute('data-pj-loaded'); });
  }, true);
  slot.addEventListener('input', function (e) {
    var r = e.target.closest('[data-bd-projection] .pj-controls input[type=range]');
    if (!r) return;
    var out = r.closest('.pj-controls').querySelector('[data-pj-out="' + r.name + '"]');
    var unit = (PJ_CONTROLS.filter(function (c) { return c.k === r.name; })[0] || {}).unit || '';
    if (out) out.textContent = parseFloat(r.value).toFixed(1) + unit;
    var box = r.closest('[data-bd-projection]');
    clearTimeout(pjTimer);
    pjTimer = setTimeout(function () { runProjection(box, false); }, 250);
  });
  slot.addEventListener('change', function (e) {
    var sel = e.target.closest('[data-bd-projection] [name=scenario]');
    if (!sel) return;
    var box = sel.closest('[data-bd-projection]');
    // A different case has its own model settings: reload it fresh.
    var headers = {'Content-Type': 'application/json', Accept: 'application/json'};
    if (csrf) headers['X-CSRFToken'] = csrf;
    fetch(pjUrl, {method: 'POST', credentials: 'same-origin', headers: headers, body: JSON.stringify({scenario: sel.value})})
      .then(function (r) { return r.json(); })
      .then(function (d) { if (d.ok) { renderProjection(box, d, false); var c = box.querySelector('.pj-controls'); if (c) c.insertAdjacentHTML('beforeend', '<output class="pj-msg" aria-live="polite"></output>'); } });
  });
  slot.addEventListener('click', function (e) {
    var b = e.target.closest('[data-pj-reset]');
    if (!b) return;
    var box = b.closest('[data-bd-projection]');
    box.removeAttribute('data-pj-loaded');
    box.querySelector('[data-pj-body]').innerHTML = '<p class="bdx-note">Loading…</p>';
    box.dispatchEvent(new Event('toggle'));
  });

  document.addEventListener('tradestaar:segments-saved', function () { load(); });
  document.addEventListener('tradestaar:intrinsic-ready', function () { load(); });
  load();
})();
