/* Investment thesis card: filed facts load with the page; the AI narrative
   runs only from a button and is polled until it finishes. */
(function () {
  'use strict';
  var slot = document.getElementById('ti-slot');
  if (!slot) return;
  var ticker = slot.getAttribute('data-ticker');
  var base = '/api/wealth/thesis-intel/' + encodeURIComponent(ticker);
  function csrf() { var m = document.querySelector('meta[name="csrf-token"]'); return m ? m.getAttribute('content') : ''; }
  var generation = 0, retries = 0;
  function load() {
    var current = ++generation;
    fetch(base, {credentials: 'same-origin', headers: {Accept: 'application/json'}})
      .then(function (r) { return r.ok ? r.json() : null; })
      .then(function (d) {
        if (current !== generation) return;
        if (!d || !d.ok) { slot.innerHTML = '<p class="vz-note">The thesis is unavailable right now.</p>'; return; }
        slot.innerHTML = d.html; wire();
        if (d.pending && retries++ < 5) {
          setTimeout(function () { if (current === generation) load(); }, 8000);
        }
      })
      .catch(function () { if (current !== generation || slot.querySelector('.ti')) return; slot.innerHTML = '<p class="vz-note">The thesis is unavailable right now.</p>'; });
  }
  function status(text) { var s = slot.querySelector('.ti-status'); if (s) s.textContent = text; }
  function poll(job, tries) {
    fetch(base + '/draft/' + job, {credentials: 'same-origin'})
      .then(function (r) { return r.json(); })
      .then(function (d) {
        if (d.pending && tries < 60) { status('Researching… ' + (d.seconds || 0) + 's'); setTimeout(function () { poll(job, tries + 1); }, 4000); return; }
        if (d.ok) load(); else status(d.error || 'The draft did not finish.');
      })
      .catch(function () { status('Lost contact with the server — try again.'); });
  }
  function wire() {
    slot.querySelectorAll('[data-ti-run]').forEach(function (b) {
      b.addEventListener('click', function () {
        generation += 1;
        status('Starting…');
        fetch(base + '/draft', {method: 'POST', credentials: 'same-origin',
          headers: {'Content-Type': 'application/json', 'X-CSRFToken': csrf()},
          body: JSON.stringify({depth: b.getAttribute('data-ti-run')})})
          .then(function (r) { return r.json(); })
          .then(function (d) { if (d.pending && d.job) poll(d.job, 0); else status(d.error || 'Could not start.'); })
          .catch(function () { status('Could not start.'); });
      });
    });
  }
  if ('IntersectionObserver' in window) {
    var io = new IntersectionObserver(function (es) { if (es.some(function (e) { return e.isIntersecting; })) { io.disconnect(); load(); } }, {rootMargin: '400px'});
    io.observe(slot);
  } else load();
})();
