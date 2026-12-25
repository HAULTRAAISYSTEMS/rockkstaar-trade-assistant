/* Research header facts (from the SEC's record of the company) and the revenue mix
   (from the company's latest annual report). Separate from the six data sections so a
   slow filing never holds up the quote, the report card or the tabs. */
(function () {
  'use strict';
  var AXIS_ORDER = ['Segments', 'Products & services', 'Geography'];
  function esc(v) {
    return String(v == null ? '' : v).replace(/[&<>"']/g, function (c) {
      return {'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[c];
    });
  }
  function money(v) {
    v = Number(v);
    if (!isFinite(v)) return '—';
    var a = Math.abs(v);
    return '$' + (a >= 1e9 ? (v / 1e9).toFixed(a >= 1e11 ? 0 : 2) + 'B' : a >= 1e6 ? (v / 1e6).toFixed(a >= 1e8 ? 0 : 1) + 'M' : Math.round(v).toLocaleString('en-US'));
  }
  function secUrl(u) { return /^https:\/\/www\.sec\.gov\//.test(String(u || '')) ? u : ''; }

  function factsHTML(f) {
    if (!f || !f.available) return '';
    var items = [['Listed on', f.exchange], ['Headquarters', f.headquarters], ['Incorporated in', f.incorporated],
                 ['Fiscal year ends', f.fiscal_year_end], ['SEC industry', f.sec_industry]];
    var html = items.filter(function (i) { return i[1]; }).map(function (i) {
      return '<span class="lab-fact"><small>' + esc(i[0]) + '</small>' + esc(i[1]) + '</span>';
    }).join('');
    var link = secUrl(f.source);
    return html + (link ? '<a class="lab-fact lab-fact--src" href="' + esc(link) + '" target="_blank" rel="noopener">SEC record ↗</a>' : '');
  }

  function axesIn(mix) {
    var list = (mix && mix.axes) || [];
    return list.slice().sort(function (a, b) { return AXIS_ORDER.indexOf(a.axis) - AXIS_ORDER.indexOf(b.axis); });
  }

  function mixHTML(mix, axisName, tries, maxTries) {
    var head = '<span class="lab-kicker">HOW IT MAKES MONEY</span>';
    if (!mix) return '';
    if (mix.pending) {
      return head + '<p class="lab-muted">' + (tries >= maxTries ? 'Still reading the annual report. Use Refresh data to check again.' : 'Reading the latest annual report…') + '</p>';
    }
    var axes = axesIn(mix);
    if (!mix.available || !axes.length) {
      return head + '<p class="lab-muted">' + esc(mix.note || 'No revenue breakdown that adds up to reported revenue was found in the latest annual report.') + '</p>';
    }
    var axis = axes.filter(function (a) { return a.axis === axisName; })[0] || axes[0];
    var tabs = axes.length > 1 ? '<div class="lab-mix-tabs" role="group" aria-label="Revenue breakdown">' + axes.map(function (a) {
      return '<button type="button" class="lab-mix-tab" data-axis="' + esc(a.axis) + '" aria-pressed="' + (a === axis) + '">' + esc(a.axis) + '</button>';
    }).join('') + '</div>' : '<span class="lab-mix-axis">' + esc(axis.axis) + '</span>';
    var bar = '<div class="lab-mixbar" role="img" aria-label="' + esc(axis.axis) + ' share of revenue">' + axis.members.map(function (m, i) {
      var w = Math.max(0, Math.min(100, m.share * 100));
      return '<i style="width:' + w.toFixed(2) + '%;opacity:' + Math.max(0.28, 1 - i * 0.12).toFixed(2) + '" title="' + esc(m.name) + ' ' + w.toFixed(0) + '%"></i>';
    }).join('') + '</div>';
    var rows = axis.members.map(function (m, i) {
      var y = m.yoy == null ? '' : '<em class="' + (m.yoy >= 0 ? 'up' : 'down') + '">' + (m.yoy >= 0 ? '+' : '') + (m.yoy * 100).toFixed(0) + '% yr/yr</em>';
      return '<li><span class="lab-mix-dot" style="opacity:' + Math.max(0.28, 1 - i * 0.12).toFixed(2) + '"></span><b>' + esc(m.name) + '</b><span>' + (m.share * 100).toFixed(0) + '%</span><span>' + money(m.value) + '</span>' + y + '</li>';
    }).join('');
    var src = secUrl(mix.source);
    var foot = '<small>Fiscal year ended ' + esc(axis.period_end) + ' · total ' + money(axis.total) + ' · SEC ' + esc(mix.form || 'annual report') + ' filed ' + esc(mix.filed || '—') +
      '. Shown only because the parts add up to reported revenue. Revenue, not profit.' + (src ? ' <a href="' + esc(src) + '" target="_blank" rel="noopener">Open the filing ↗</a>' : '') + '</small>';
    return head + tabs + bar + '<ul class="lab-mix-rows">' + rows + '</ul>' + foot;
  }

  var api = {esc: esc, money: money, factsHTML: factsHTML, mixHTML: mixHTML, axesIn: axesIn};
  if (typeof module !== 'undefined' && module.exports) module.exports = api;
  if (typeof document === 'undefined') return;

  var lab = document.getElementById('lab');
  if (!lab || !lab.dataset.ticker) return;
  var ticker = lab.dataset.ticker, factsEl = document.getElementById('lab-facts'), mixEl = document.getElementById('lab-mix');
  var axisName = '', tries = 0, MAX = 8, last = null, timer = null;

  function paint() {
    if (!last) return;
    var fh = factsHTML(last.facts);
    if (factsEl) { factsEl.innerHTML = fh; factsEl.hidden = !fh; }
    if (mixEl) {
      var mh = mixHTML(last.mix, axisName, tries, MAX);
      mixEl.innerHTML = mh; mixEl.hidden = !mh;
    }
  }
  function load() {
    clearTimeout(timer);
    fetch('/api/company-lab/' + encodeURIComponent(ticker) + '/profile', {cache: 'no-store'})
      .then(function (r) { return r.ok ? r.json() : null; })
      .then(function (res) {
        if (!res || !res.data) { if (res && res.status !== 'error' && tries++ < MAX) timer = setTimeout(load, 6000); return; }
        last = res.data; tries += last.mix && last.mix.pending ? 1 : 0; paint();
        if (last.mix && last.mix.pending && tries < MAX) timer = setTimeout(load, 8000);
      })
      .catch(function () { /* decorative: the page works without it */ });
  }
  if (mixEl) mixEl.addEventListener('click', function (e) {
    var b = e.target.closest && e.target.closest('.lab-mix-tab');
    if (b) { axisName = b.dataset.axis; paint(); }
  });
  var refresh = document.getElementById('lab-refresh');
  if (refresh) refresh.addEventListener('click', function () { tries = 0; load(); });
  load();
})();
