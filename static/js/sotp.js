/* Sum-of-the-parts card: loads into #sotp-slot on scroll, saves the user's
   segment multiples and option estimates, and re-renders from the server. */
(function () {
  'use strict';
  var slot = document.getElementById('sotp-slot');
  if (!slot) return;
  var ticker = slot.getAttribute('data-ticker');
  var url = '/api/wealth/sotp/' + encodeURIComponent(ticker);
  var tries = 0;
  function csrf() { var m = document.querySelector('meta[name="csrf-token"]'); return m ? m.content : ''; }
  function show(html) { slot.innerHTML = html; wire(); }
  function load() {
    fetch(url, {credentials: 'same-origin', headers: {Accept: 'application/json'}})
      .then(function (r) { return r.ok ? r.json() : null; })
      .then(function (d) {
        if (!d || !d.ok) { slot.innerHTML = '<p class="vz-note">Sum of the parts is unavailable right now.</p>'; return; }
        show(d.html);
        if (!d.pending && tries > 0) document.dispatchEvent(new Event('tradestaar:segments-saved'));
        if (d.pending && tries++ < 6) setTimeout(load, 10000);
      })
      .catch(function () { slot.innerHTML = '<p class="vz-note">Sum of the parts is unavailable right now.</p>'; });
  }
  function collect(form) {
    var out = {multiples: {}, options: [], discount: null};
    form.querySelectorAll('input[name^="m:"]').forEach(function (i) {
      if (i.getAttribute('data-default') && !i.dataset.touched) return;
      if (i.value !== '') out.multiples[i.name.slice(2)] = Number(i.value);
    });
    form.querySelectorAll('.sotp-opt').forEach(function (row) {
      var g = function (n) { var i = row.querySelector('input[name="o:' + n + '"]'); return i ? i.value.trim() : ''; };
      if (!g('name')) return;
      out.options.push({name: g('name'), value_b: g('value_b') === '' ? null : Number(g('value_b')),
                        // The form is always in percent. The server also accepts fractions (1 means certainty).
                        probability: g('probability') === '' ? null : Number(g('probability')) / 100,
                        years: g('years') === '' ? null : Number(g('years'))});
    });
    var d = form.querySelector('input[name="discount"]'); out.discount = d && d.value !== '' ? Number(d.value) : null;
    return out;
  }
  function post(body, form) {
    var msg = form && form.querySelector('.sotp-msg'); if (msg) msg.textContent = 'Saving…';
    fetch(url, {method: 'POST', credentials: 'same-origin',
                headers: {'Content-Type': 'application/json', Accept: 'application/json', 'X-CSRFToken': csrf()},
                body: JSON.stringify(body)})
      .then(function (r) { return r.json(); })
      .then(function (d) {
        if (d.ok) {
          show(d.html);
          document.dispatchEvent(new Event('tradestaar:segments-saved'));
        }
        else if (msg) msg.textContent = (d.notes || ['Could not save.']).join(' ');
      })
      .catch(function () { if (msg) msg.textContent = 'Could not save.'; });
  }
  function wire() {
    var form = slot.querySelector('.sotp-form');
    if (!form) return;
    form.querySelectorAll('input[name^="m:"]').forEach(function (i) {
      i.addEventListener('input', function () { i.dataset.touched = '1'; });
    });
    form.addEventListener('submit', function (e) { e.preventDefault(); post(collect(form), form); });
    var reset = form.querySelector('.sotp-reset');
    if (reset) reset.addEventListener('click', function () { post({reset: true}, form); });
  }
  if ('IntersectionObserver' in window) {
    var io = new IntersectionObserver(function (es) { if (es.some(function (e) { return e.isIntersecting; })) { io.disconnect(); load(); } }, {rootMargin: '300px'});
    io.observe(slot);
  } else load();
})();
