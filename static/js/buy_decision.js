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
  document.addEventListener('tradestaar:intrinsic-ready', function () { load(); });
  load();
})();
