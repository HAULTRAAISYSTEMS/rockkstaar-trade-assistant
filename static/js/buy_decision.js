/* Long-term buy decision card on the Thesis page. */
(function () {
  'use strict';
  var slot = document.getElementById('bd-slot');
  if (!slot) return;
  var url = '/api/thesis/decision/' + encodeURIComponent(slot.getAttribute('data-ticker'));
  var csrf = (document.querySelector('meta[name="csrf-token"]') || {}).content;
  function show(d) { slot.innerHTML = d && d.ok ? d.html : '<p class="vz-note">' + ((d && d.error) || 'The buy decision is unavailable right now.') + '</p>'; }
  function load(opts) {
    return fetch(url, Object.assign({credentials: 'same-origin', headers: {Accept: 'application/json'}}, opts || {}))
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
  document.addEventListener('tradestaar:intrinsic-ready', function () { load(); });
  load();
})();
