/* Why-I-own-it journal on the Thesis page. */
(function () {
  'use strict';
  var slot = document.getElementById('oj-slot');
  if (!slot) return;
  var url = '/api/wealth/own-journal/' + encodeURIComponent(slot.getAttribute('data-ticker'));
  var csrf = (document.querySelector('meta[name="csrf-token"]') || {}).content;
  function show(d) { slot.innerHTML = d && d.ok ? d.html : '<p class="vz-note">' + ((d && d.error) || 'The journal is unavailable right now.') + '</p>'; }
  function load(opts) {
    return fetch(url, Object.assign({credentials: 'same-origin', headers: {Accept: 'application/json'}}, opts || {}))
      .then(function (r) { return r.json(); })
      .then(function (d) { if (d && !d.ok && opts) { var m = slot.querySelector('[data-oj-msg]'); if (m) { m.textContent = d.error; return; } } show(d); })
      .catch(function () { show(null); });
  }
  slot.addEventListener('submit', function (e) {
    var form = e.target.closest('[data-oj-form]');
    if (!form) return;
    e.preventDefault();
    var reasons = [];
    form.querySelectorAll('.oj-row').forEach(function (row) {
      var text = row.querySelector('[name=text]').value.trim();
      if (!text) return;
      var item = {text: text};
      var metric = row.querySelector('[name=metric]').value;
      var value = row.querySelector('[name=value]').value;
      if (metric && value !== '') { item.metric = metric; item.op = row.querySelector('[name=op]').value; item.value = parseFloat(value); }
      reasons.push(item);
    });
    var headers = {'Content-Type': 'application/json', Accept: 'application/json'};
    if (csrf) headers['X-CSRFToken'] = csrf;
    load({method: 'POST', headers: headers, body: JSON.stringify({reasons: reasons})});
  });
  if ('IntersectionObserver' in window) {
    var io = new IntersectionObserver(function (es) { if (es.some(function (x) { return x.isIntersecting; })) { io.disconnect(); load(); } }, {rootMargin: '400px'});
    io.observe(slot);
  } else load();
})();
