/* Valuation methods card: which models fit this business, loaded after the
   page (and again when the intrinsic model finishes building). */
(function () {
  'use strict';
  var slot = document.getElementById('vm-slot');
  // The decision response includes this table from the very same snapshot.
  if (!slot || document.getElementById('bd-slot')) return;
  var ticker = slot.getAttribute('data-ticker');
  var revision = 0;
  function load() {
    var request = ++revision;
    fetch('/api/thesis/methods/' + encodeURIComponent(ticker), {credentials: 'same-origin', headers: {Accept: 'application/json'}})
      .then(function (r) { return r.ok ? r.json() : null; })
      .then(function (d) { if (request !== revision) return; slot.innerHTML = d && d.ok ? d.html : '<p class="vz-note">Valuation methods are unavailable right now.</p>'; })
      .catch(function () { if (request !== revision) return; slot.innerHTML = '<p class="vz-note">Valuation methods are unavailable right now.</p>'; });
  }
  document.addEventListener('tradestaar:intrinsic-ready', load);
  document.addEventListener('tradestaar:segments-saved', load);
  load();
})();
