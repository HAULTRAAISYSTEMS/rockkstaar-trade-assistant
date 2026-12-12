/* Valuation journal: saved models compared report to report. */
(function () {
  'use strict';
  var slot = document.getElementById('ej-slot');
  if (!slot) return;
  var ticker = slot.getAttribute('data-ticker');
  function load() {
    fetch('/api/wealth/intrinsic/' + encodeURIComponent(ticker) + '/journal', {credentials: 'same-origin', headers: {Accept: 'application/json'}})
      .then(function (r) { return r.ok ? r.json() : null; })
      .then(function (d) { slot.innerHTML = d && d.ok ? d.html : '<p class="vz-note">The valuation journal is unavailable right now.</p>'; })
      .catch(function () { slot.innerHTML = '<p class="vz-note">The valuation journal is unavailable right now.</p>'; });
  }
  document.addEventListener('tradestaar:intrinsic-ready', load);
  if ('IntersectionObserver' in window) {
    var io = new IntersectionObserver(function (es) { if (es.some(function (e) { return e.isIntersecting; })) { io.disconnect(); load(); } }, {rootMargin: '400px'});
    io.observe(slot);
  } else load();
})();
