/* Valuation methods card: which models fit this business, loaded after the
   page (and again when the intrinsic model finishes building). */
(function () {
  'use strict';
  var slot = document.getElementById('vm-slot');
  if (!slot) return;
  var ticker = slot.getAttribute('data-ticker');
  function load() {
    fetch('/api/thesis/methods/' + encodeURIComponent(ticker), {credentials: 'same-origin', headers: {Accept: 'application/json'}})
      .then(function (r) { return r.ok ? r.json() : null; })
      .then(function (d) { slot.innerHTML = d && d.ok ? d.html : '<p class="vz-note">Valuation methods are unavailable right now.</p>'; })
      .catch(function () { slot.innerHTML = '<p class="vz-note">Valuation methods are unavailable right now.</p>'; });
  }
  document.addEventListener('tradestaar:intrinsic-ready', load);
  load();
})();
