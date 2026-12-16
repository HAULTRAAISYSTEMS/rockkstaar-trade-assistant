/* Buy targets card: loads the fundamental entry zones and the seven
   load-the-boat qualifications, and saves customized zone boundaries. */
(function () {
  'use strict';
  var slot = document.getElementById('bt-slot');
  if (!slot) return;
  var ticker = slot.getAttribute('data-ticker');
  function csrf() { var m = document.querySelector('meta[name="csrf-token"]'); return m ? m.getAttribute('content') : ''; }
  function load() {
    fetch('/api/wealth/buy-targets/' + encodeURIComponent(ticker) + '?view=zones', {credentials: 'same-origin', headers: {Accept: 'application/json'}})
      .then(function (r) { return r.ok ? r.json() : null; })
      .then(function (d) {
        if (!d || !d.html) { slot.innerHTML = '<p class="vz-note">Buy targets are unavailable right now.</p>'; return; }
        slot.innerHTML = d.html;
        wire();
      })
      .catch(function () { slot.innerHTML = '<p class="vz-note">Buy targets are unavailable right now.</p>'; });
  }
  function save(body) {
    var note = slot.querySelector('.bt-saved');
    if (note) note.textContent = 'Saving…';
    return fetch('/api/wealth/buy-targets/settings', {method: 'POST', credentials: 'same-origin',
      headers: {'Content-Type': 'application/json', 'X-CSRFToken': csrf()}, body: JSON.stringify(body)})
      .then(function (r) { return r.json().catch(function () { return {ok: false}; }); })
      .then(function (d) {
        if (d && d.ok) { load(); return; }
        if (note) note.textContent = (d && d.notes && d.notes.length) ? d.notes.join(' ') : 'Not saved.';
      });
  }
  function wire() {
    var form = slot.querySelector('[data-bt-form]');
    if (!form) return;
    form.addEventListener('submit', function (e) {
      e.preventDefault();
      var body = {};
      var keys = form.hasAttribute('data-six') ? ['aggressive', 'strong', 'gradual', 'premium', 'significant']
        : ['pricey', 'fair_low', 'accumulate_low', 'strong_low'];
      keys.forEach(function (k) {
        var v = parseFloat(form.elements[k].value);
        if (!isNaN(v)) body[k] = v / 100;
      });
      save(body);
    });
    var reset = slot.querySelector('[data-bt-reset]');
    if (reset) reset.addEventListener('click', function () { save({reset: true}); });
  }
  document.addEventListener("tradestaar:intrinsic-ready", load);
  var section = slot.closest('details');
  if (!section || section.open) load();
  else section.addEventListener('toggle', function firstOpen() {
    if (!section.open) return;
    section.removeEventListener('toggle', firstOpen);
    load();
  });
})();
