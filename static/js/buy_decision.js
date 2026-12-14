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
  var attempt = 0, buildTimer = null;
  function show(d) {
    slot.innerHTML = d && d.ok ? d.html : '<p class="vz-note">' + ((d && d.error) || 'The buy decision is unavailable right now.') + '</p>';
    loadPeers();
    clearTimeout(buildTimer);
    if (slot.querySelector('[data-bd-building]')) {
      // First visit: the model is being built from SEC filings. Check again shortly.
      buildTimer = setTimeout(function () { attempt += 1; load(); }, 10000);
    }
  }
  function load(opts) {
    return fetch(url + (opts ? '' : '?attempt=' + attempt), Object.assign({credentials: 'same-origin', headers: {Accept: 'application/json'}}, opts || {}))
      .then(function (r) { return r.json(); }).then(show)
      .catch(function () { show(null); });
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
        set('buy_below', fmtUsd(m.buy_below));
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
  document.addEventListener('tradestaar:intrinsic-ready', function () { load(); });
  load();
})();
