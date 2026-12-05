/* Intelligence Hub on existing pages: the earnings report dossier, holding
   intelligence chips, and the investor's morning brief. One file, no new
   pages; each part wakes only when its markup is on the page. */
(function () {
  'use strict';
  var esc = function (s) { return String(s == null ? '' : s).replace(/[&<>"']/g, function (c) { return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]; }); };
  var csrf = function () { var m = document.querySelector('meta[name="csrf-token"]'); return m ? m.content : ''; };
  function money(v) {
    if (v == null) return '—';
    var a = Math.abs(v), s = v < 0 ? '-' : '';
    if (a >= 1e9) return s + '$' + (a / 1e9).toFixed(2) + 'B';
    if (a >= 1e6) return s + '$' + (a / 1e6).toFixed(1) + 'M';
    if (a >= 1e3) return s + '$' + (a / 1e3).toFixed(0) + 'K';
    return s + '$' + a.toFixed(2);
  }
  var pct = function (v) { return v == null ? '—' : (v * 100).toFixed(1) + '%'; };
  var eps = function (v) { return v == null ? '—' : (v < 0 ? '-$' : '$') + Math.abs(v).toFixed(2); };
  function chg(c) {
    if (!c) return '<span class="ix-muted">—</span>';
    var up = c.value >= 0;
    return '<span class="' + (up ? 'ix-up' : 'ix-down') + '">' + (up ? '+' : '') + c.value.toFixed(1) + (c.kind === 'pts' ? ' pts' : '%') + '</span>';
  }
  function ago(iso) {
    if (!iso) return '';
    var s = (Date.now() - Date.parse(iso)) / 1000;
    if (!isFinite(s)) return '';
    if (s < 120) return 'just now';
    if (s < 7200) return Math.round(s / 60) + ' min ago';
    if (s < 172800) return Math.round(s / 3600) + ' h ago';
    return Math.round(s / 86400) + ' days ago';
  }
  function getJSON(url, opts) {
    return fetch(url, Object.assign({ credentials: 'same-origin', headers: { Accept: 'application/json', 'X-CSRFToken': csrf() } }, opts || {}))
      .then(function (r) { return r.json(); });
  }

  /* ── Speech (iPhone: speak inside the tap) ── */
  var speaking = null;
  function speak(btn, text) {
    var synth = window.speechSynthesis;
    if (!synth || typeof SpeechSynthesisUtterance === 'undefined') { btn.textContent = 'Voice unavailable'; btn.disabled = true; return; }
    if (speaking === btn) { synth.cancel(); speaking = null; btn.classList.remove('is-on'); btn.lastChild.textContent = ' Listen'; return; }
    if (synth.speaking || synth.pending) synth.cancel();
    var u = new SpeechSynthesisUtterance(text);
    u.rate = 1.02;
    u.onend = u.onerror = function () { if (speaking === btn) { speaking = null; btn.classList.remove('is-on'); btn.lastChild.textContent = ' Listen'; } };
    speaking = btn; btn.classList.add('is-on'); btn.lastChild.textContent = ' Stop';
    synth.speak(u);
  }
  function playBtn(text) {
    var b = document.createElement('button');
    b.type = 'button'; b.className = 'ix-play';
    b.innerHTML = '<span aria-hidden="true">▶</span><span> Listen</span>';
    b.addEventListener('click', function () { speak(b, typeof text === 'function' ? text() : text); });
    return b;
  }

  /* ── Report dossier (Earnings Center) ── */
  var METRICS = [
    { k: 'revenue', label: 'Revenue', fmt: money, kind: 'bar' },
    { k: 'eps', label: 'EPS', fmt: eps, kind: 'bar' },
    { k: 'margins', label: 'Margins', fmt: pct, kind: 'line', lines: [['gross_margin', 'Gross'], ['operating_margin', 'Operating'], ['net_margin', 'Net']] },
    { k: 'fcf', label: 'Free cash flow', fmt: money, kind: 'bar' },
    { k: 'debt', label: 'Debt', fmt: money, kind: 'bar' }
  ];
  var ROWS = { revenue: ['Revenue', money], gross_margin: ['Gross margin', pct], operating_margin: ['Operating margin', pct], fcf_margin: ['FCF margin', pct], net_margin: ['Net margin', pct],
    net_income: ['Net income', money], eps: ['EPS (diluted)', eps], fcf: ['Free cash flow', money], debt: ['Debt', money] };

  function chart(qs, m) {
    var W = 640, H = 200, P = { l: 8, r: 8, t: 14, b: 26 };
    var n = qs.length; if (!n) return '<p class="ix-muted">No filed quarters to chart.</p>';
    var series = m.kind === 'line' ? m.lines.map(function (l) { return qs.map(function (q) { return q[l[0]]; }); }) : [qs.map(function (q) { return q[m.k]; })];
    var all = [].concat.apply([], series).filter(function (v) { return v != null; });
    if (!all.length) return '<p class="ix-muted">' + esc(m.label) + ' is not in the filed data for these quarters.</p>';
    var lo = Math.min(0, Math.min.apply(null, all)), hi = Math.max(0, Math.max.apply(null, all));
    if (hi === lo) hi = lo + 1;
    var cw = (W - P.l - P.r) / n, y = function (v) { return P.t + (hi - v) / (hi - lo) * (H - P.t - P.b); };
    var svg = '<svg viewBox="0 0 ' + W + ' ' + H + '" class="ix-chart" role="img" aria-label="' + esc(m.label) + ' by quarter">';
    svg += '<line x1="' + P.l + '" x2="' + (W - P.r) + '" y1="' + y(0) + '" y2="' + y(0) + '" class="ix-zero"/>';
    if (m.kind === 'bar') {
      qs.forEach(function (q, i) {
        var v = q[m.k]; if (v == null) return;
        var x = P.l + i * cw + cw * 0.18, w = cw * 0.64, top = Math.min(y(v), y(0)), h = Math.max(1.5, Math.abs(y(v) - y(0)));
        svg += '<rect x="' + x.toFixed(1) + '" y="' + top.toFixed(1) + '" width="' + w.toFixed(1) + '" height="' + h.toFixed(1) + '" rx="3" class="ix-bar' +
          (v < 0 ? ' is-neg' : '') + (q.release_only ? ' is-release' : '') + (i === n - 1 ? ' is-last' : '') + '" data-i="' + i + '"><title>' + esc(q.label + ': ' + m.fmt(v)) + '</title></rect>';
      });
    } else {
      series.forEach(function (s, si) {
        var d = '', pen = false;
        s.forEach(function (v, i) { if (v == null) { pen = false; return; } var x = P.l + i * cw + cw / 2; d += (pen ? 'L' : 'M') + x.toFixed(1) + ' ' + y(v).toFixed(1); pen = true; });
        svg += '<path d="' + d + '" class="ix-line is-' + si + '"/>';
        s.forEach(function (v, i) { if (v != null) svg += '<circle cx="' + (P.l + i * cw + cw / 2).toFixed(1) + '" cy="' + y(v).toFixed(1) + '" r="3.2" class="ix-dot is-' + si + '" data-i="' + i + '"><title>' + esc(qs[i].label + ' ' + m.lines[si][1] + ': ' + pct(v)) + '</title></circle>'; });
      });
    }
    qs.forEach(function (q, i) { if (n <= 8 || i % 2 === (n - 1) % 2) svg += '<text x="' + (P.l + i * cw + cw / 2).toFixed(1) + '" y="' + (H - 8) + '" class="ix-xl">' + esc(q.label) + '</text>'; });
    svg += '</svg>';
    var legend = m.kind === 'line' ? '<div class="ix-legend">' + m.lines.map(function (l, i) { return '<span class="is-' + i + '">' + esc(l[1]) + '</span>'; }).join('') + '</div>' : '';
    return svg + legend;
  }

  /* Segments, product lines and geography from the latest annual report */
  function segmentsHTML(sg) {
    var h = '<section class="ix-sec ix-seg"><h4>Where the revenue comes from</h4>';
    if (!sg.available) return h + '<p class="ix-note">' + esc(sg.note || 'No breakdown available.') + '</p></section>';
    sg.axes.forEach(function (ax) {
      var y = ax.years[0];
      h += '<div class="ix-seg-axis"><h5>' + esc(ax.axis) + ' <small>fiscal year ended ' + esc(y.period_end) + ' · ' + money(y.total) + '</small></h5>' +
        '<div class="ix-seg-bar" role="img" aria-label="' + esc(ax.axis) + ' revenue mix">' +
        y.members.map(function (m, i) { return '<span style="--w:' + (m.share * 100).toFixed(2) + '%" class="is-' + (i % 6) + '" title="' + esc(m.name + ': ' + (m.share * 100).toFixed(1) + '%') + '"></span>'; }).join('') +
        '</div><ul class="ix-seg-list">' + y.members.map(function (m, i) {
          return '<li><i class="is-' + (i % 6) + '"></i><b>' + esc(m.name) + '</b><span>' + money(m.value) + '</span><span>' + (m.share * 100).toFixed(1) + '%</span>' +
            (m.yoy != null ? chg({ kind: 'pct', value: m.yoy * 100 }) : '<span class="ix-muted">—</span>') + '</li>';
        }).join('') + '</ul></div>';
    });
    return h + '<p class="ix-note">' + esc(sg.note) + (sg.source ? ' · <a href="' + esc(sg.source) + '" target="_blank" rel="noopener">Annual report</a>' : '') + '</p></section>';
  }

  function briefHTML(b) {
    var list = function (title, xs, cls) { return xs && xs.length ? '<div class="ix-brief-col ' + (cls || '') + '"><h5>' + title + '</h5><ul>' + xs.map(function (x) { return '<li>' + esc(x) + '</li>'; }).join('') + '</ul></div>' : ''; };
    return '<p class="ix-headline">' + esc(b.headline) + '</p><div class="ix-brief-grid">' +
      list('Improved', b.improved, 'is-good') + list('Deteriorated', b.deteriorated, 'is-bad') + list('Guidance', b.guidance) +
      list('Risks', b.risks, 'is-bad') + list('Material', b.material) + '</div>';
  }
  function briefSpeech(t, b) {
    var parts = [t + ' executive brief.', b.headline];
    [['Improved', b.improved], ['Deteriorated', b.deteriorated], ['Guidance', b.guidance], ['Risks', b.risks]].forEach(function (p) { if (p[1] && p[1].length) parts.push(p[0] + ': ' + p[1].join(' ')); });
    return parts.join(' ');
  }

  function renderDossier(slot, d) {
    var t = d.ticker, qs = d.quarters || [], comp = d.comparison || {}, b = d.brief || {};
    var conf = { high: 'High', medium: 'Medium', low: 'Low' }[d.confidence] || 'Unknown';
    var src = (d.sources || []).map(function (s) { return s.url ? '<a href="' + esc(s.url) + '" target="_blank" rel="noopener">' + esc(s.name) + '</a>' : esc(s.name); }).join(' · ');
    var h = '<div class="ix-dossier">';
    h += '<header class="ix-dhead"><h3>' + esc(t) + ' report dossier</h3><span class="ix-fresh" data-conf="' + esc(d.confidence || '') + '">' + conf + ' confidence · ' +
      (d.as_of ? 'latest filing ' + esc(d.as_of) : 'no filing date') + (d.fetched_at ? ' · read ' + esc(ago(d.fetched_at)) : '') + '</span></header>';

    h += '<section class="ix-sec ix-brief" data-brief><div class="ix-sec-head"><h4>Executive brief</h4><div class="ix-brief-actions"></div></div><div class="ix-brief-body">' + briefHTML(b) + '</div>' +
      '<p class="ix-note ix-brief-by">' + (b.by === 'ai' ? 'Written by AI (' + esc(b.model || '') + ') from the figures on this panel only' + (b.cached ? ' · shared copy, no new cost' : '') : 'Written by rules from the figures on this panel') +
      (b.ai_note ? ' · ' + esc(b.ai_note) : '') + '.</p></section>';

    if (comp.rows && comp.rows.length) {
      h += '<section class="ix-sec"><h4>' + esc(comp.latest || 'Latest') + ' vs ' + esc(comp.previous || 'prior quarter') + ' and ' + esc(comp.year_ago || 'a year ago') + '</h4><div class="ix-scroll"><table class="ix-table"><thead><tr><th>Metric</th><th>Latest</th><th>vs prior qtr</th><th>vs year ago</th></tr></thead><tbody>';
      comp.rows.forEach(function (r) {
        // A row the server adds before this file knows it must not break the panel.
        var R = ROWS[r.key] || [r.key.replace(/_/g, ' ').replace(/^./, function (c) { return c.toUpperCase(); }), /margin/.test(r.key) ? pct : money];
        h += '<tr><td>' + R[0] + '</td><td>' + R[1](r.current) + '</td><td>' + chg(r.qoq) + '</td><td>' + chg(r.yoy) + '</td></tr>'; });
      h += '</tbody></table></div>' + (qs.length && qs[qs.length - 1].release_only ? '<p class="ix-note">Latest quarter is from the press release, which does not state every line; the rest arrives with the 10-Q.</p>' : '') + '</section>';
    }

    h += '<section class="ix-sec"><div class="ix-sec-head"><h4>' + qs.length + ' quarters</h4><div class="ix-chips" role="tablist">' +
      METRICS.map(function (m, i) { return '<button type="button" role="tab" class="ix-chip' + (i === 0 ? ' is-on' : '') + '" data-m="' + i + '">' + m.label + '</button>'; }).join('') +
      '</div></div><div class="ix-chart-wrap">' + chart(qs, METRICS[0]) + '</div>' +
      (qs.some(function (q) { return q.release_only; }) ? '<p class="ix-note">Last bar: the company\'s press release (unaudited) — the 10-Q has not been filed yet.</p>' : '') +
      (qs.some(function (q) { return (q.derived || []).length; }) ? '<p class="ix-note">Fiscal Q4 and quarterly cash flow are derived from filed year-to-date figures (full year minus nine months).</p>' : '') + '</section>';

    var tr = d.guidance_track || [];
    h += '<section class="ix-sec"><h4>Guidance vs delivered</h4>';
    if (tr.length) {
      h += '<div class="ix-scroll"><table class="ix-table"><thead><tr><th>Quarter</th><th>Metric</th><th>Guided</th><th>Delivered</th><th></th></tr></thead><tbody>';
      tr.slice(-8).reverse().forEach(function (g) {
        var f = g.metric === 'revenue' ? money : eps;
        var guided = g.guided_low != null && g.guided_high != null ? f(g.guided_low) + '–' + f(g.guided_high) : f(g.guided_mid);
        h += '<tr><td>' + esc(g.period) + '</td><td class="ix-t">' + esc(g.metric) + '</td><td>' + guided + '</td><td>' + f(g.actual) + '</td><td><span class="ix-tag is-' + g.outcome + '">' + { above: 'Above', within: 'Within', below: 'Below' }[g.outcome] + '</span></td></tr>';
      });
      h += '</tbody></table></div>';
    } else {
      h += '<p class="ix-note">' + (d.releases_on_record ? d.releases_on_record + ' release' + (d.releases_on_record === 1 ? '' : 's') + ' on record; ' : '') + 'needs two consecutive releases with guidance. The past year of 8-Ks is read automatically after the next verified release.</p>';
    }
    h += '</section>';

    var impact = d.valuation_impact || {};
    var valuationChange = impact.change;
    var valuationText = valuationChange ? 'Base intrinsic value ' + valuationChange.direction + ' from ' +
      eps(valuationChange.previous) + ' to ' + eps(valuationChange.current) + '.'
      : impact.financials_pending ? 'Valuation is pending comparable filed cash-flow and balance-sheet evidence.'
      : 'Open the DCF workbench to review the model and its assumptions.';
    h += '<section class="ix-sec"><h4>Valuation impact</h4><p>' + esc(valuationText) +
      ' <a href="/wealth/valuation?ticker=' + encodeURIComponent(t) + '#intrinsic-value">Review intrinsic value</a></p></section>';
    if ((d.red_flags || []).length) h += '<section class="ix-sec"><h4>Red flags</h4><ul class="ix-flags">' + d.red_flags.map(function (f) { return '<li class="is-' + f.level + '">' + esc(f.text) + '</li>'; }).join('') + '</ul></section>';
    h += segmentsHTML(d.segments || {});
    h += '<footer class="ix-src">Sources: ' + (src || 'none') + (d.result && d.result.url ? ' · <a href="' + esc(d.result.url) + '" target="_blank" rel="noopener">Latest release</a>' : '') + '</footer></div>';
    slot.innerHTML = h;

    var wrap = slot.querySelector('.ix-chart-wrap');
    slot.querySelectorAll('.ix-chip').forEach(function (c) {
      c.addEventListener('click', function () {
        slot.querySelectorAll('.ix-chip').forEach(function (o) { o.classList.toggle('is-on', o === c); });
        wrap.innerHTML = chart(qs, METRICS[+c.dataset.m]);
      });
    });
    var actions = slot.querySelector('.ix-brief-actions');
    var current = b;
    actions.appendChild(playBtn(function () { return briefSpeech(t, current); }));
    if (b.by !== 'ai' && d.ai && d.ai.configured) {
      var w = document.createElement('button');
      w.type = 'button'; w.className = 'ix-ai';
      w.textContent = d.ai.left >= d.ai.estimate ? 'Write with AI · ~' + Math.round(d.ai.estimate * 100) + '¢' : 'AI limit reached today';
      w.disabled = d.ai.left < d.ai.estimate;
      w.addEventListener('click', function () {
        w.disabled = true; w.textContent = 'Writing…';
        getJSON('/api/intel/brief/' + encodeURIComponent(t), { method: 'POST' }).then(function (r) {
          if (!r.ok) throw new Error();
          current = r.brief;
          slot.querySelector('.ix-brief-body').innerHTML = briefHTML(r.brief);
          slot.querySelector('.ix-brief-by').textContent = r.brief.by === 'ai' ? 'Written by AI (' + (r.brief.model || '') + ') from the figures on this panel only' + (r.brief.cost ? ' · cost $' + r.brief.cost.toFixed(3) : ' · shared copy, no new cost') + '.' : (r.brief.ai_note || 'AI unavailable.');
          w.remove();
        }).catch(function () { w.disabled = false; w.textContent = 'Try again'; });
      });
      actions.appendChild(w);
    }
  }

  function openDossier(btn) {
    var li = btn.closest('[data-dossier-host]') || btn.parentNode;
    var slot = li.querySelector('.ix-slot');
    if (!slot) return;
    var open = !slot.hidden;
    slot.hidden = open;
    btn.setAttribute('aria-expanded', String(!open));
    btn.textContent = open ? 'Report dossier' : 'Close dossier';
    if (open || slot.dataset.loaded) return;
    slot.innerHTML = '<p class="ix-note ix-loading">Reading filed quarters and releases…</p>';
    getJSON('/api/intel/dossier/' + encodeURIComponent(btn.dataset.dossier)).then(function (d) {
      if (!d.ok) throw new Error(d.error);
      slot.dataset.loaded = '1';
      renderDossier(slot, d);
    }).catch(function (e) { if (window.console) console.error('dossier', e && e.stack || e); slot.innerHTML = '<p class="ix-note">The dossier could not load. Other earnings data on this page is unaffected.</p>'; });
  }
  document.querySelectorAll('[data-dossier]').forEach(function (b) {
    b.addEventListener('click', function () { openDossier(b); });
    if (b.dataset.autoOpen === '1') openDossier(b);
  });

  /* ── Holding intelligence chips (Holdings, Next Dollar evidence) ── */
  var TONE = { Strengthening: 'gain', Intact: 'cyan', Weakening: 'amber', Broken: 'loss', 'Insufficient Evidence': 'neutral' };
  var ZONE = { deep: 'Deep value', attractive: 'Attractive', fair: 'Fair value', expensive: 'Expensive', extreme: 'Extremely expensive' };
  function chipsFor(t, x) {
    var th = x.thesis || {}, m = x.mcff || {}, h = '';
    h += '<button type="button" class="ix-pill" data-tone="' + (TONE[th.status] || 'neutral') + '" data-ix-more>Thesis · ' + esc(th.status || '—') + '</button>';
    if (m.now) h += '<span class="ix-pill" title="M.C.F.F. ' + esc(m.now_on || '') + (m.before ? ' · before: ' + esc(m.before) + ' (' + esc(m.before_on || '') + ')' : '') + '">M.C.F.F. ' + (m.before && m.before !== m.now ? esc(m.before) + ' → ' : '') + esc(m.now) + '</span>';
    if (x.growth && x.growth.length) { var g = x.growth[x.growth.length - 1]; h += '<span class="ix-pill" data-tone="' + (g >= 0 ? 'gain' : 'loss') + '" title="Revenue growth y/y, last quarters: ' + x.growth.join('%, ') + '%">Rev ' + (g >= 0 ? '+' : '') + g + '% y/y' + (x.growth.length > 1 ? (g > x.growth[x.growth.length - 2] ? ' ↑' : (g < x.growth[x.growth.length - 2] ? ' ↓' : '')) : '') + '</span>'; }
    if (x.valuation && x.valuation.zone) h += '<span class="ix-pill" title="Base-case fair value ' + money(x.valuation.fair) + ' on ' + esc(x.valuation.on || '') + '">' + esc(ZONE[x.valuation.zone] || x.valuation.zone) + (x.valuation.fair ? ' · fair ' + money(x.valuation.fair) : '') + '</span>';
    if (x.earnings && x.earnings.label) h += '<span class="ix-pill" data-tone="' + ({ BEAT: 'gain', MISS: 'loss', MEET: 'amber' }[x.earnings.eps] || 'neutral') + '">' + esc(x.earnings.label) + (x.earnings.eps ? ' · EPS ' + esc(x.earnings.eps) : '') + '</span>';
    if (!x.quarters_ready) h += '<span class="ix-pill is-quiet">reading filings…</span>';
    return h;
  }
  function detailFor(x) {
    var th = x.thesis || {}, out = '<ul>';
    (th.reasons || []).forEach(function (r) { out += '<li>' + esc(r) + '</li>'; });
    (x.red_flags || []).forEach(function (f) { if ((th.reasons || []).indexOf(f.text) < 0) out += '<li class="is-flag">' + esc(f.text) + '</li>'; });
    out += '</ul><small>' + esc(th.confidence ? th.confidence.charAt(0).toUpperCase() + th.confidence.slice(1) + ' confidence' : '') + (x.source ? ' · ' + esc(x.source) : '') + (x.as_of ? ' · latest filing ' + esc(x.as_of) : '') + '</small>';
    return out;
  }
  var slots = Array.prototype.slice.call(document.querySelectorAll('[data-intel-ticker]'));
  if (slots.length) {
    var want = slots.map(function (s) { return s.dataset.intelTicker; }).filter(function (v, i, a) { return a.indexOf(v) === i; });
    var load = function (tries) {
      getJSON('/api/intel/holdings?t=' + encodeURIComponent(want.join(','))).then(function (r) {
        if (!r.ok) return;
        var pending = false;
        slots.forEach(function (s) {
          var x = r.holdings[s.dataset.intelTicker]; if (!x) return;
          if (!x.quarters_ready) pending = true;
          s.innerHTML = chipsFor(s.dataset.intelTicker, x) + '<div class="ix-more" hidden>' + detailFor(x) + '</div>';
          var more = s.querySelector('[data-ix-more]');
          if (more) more.addEventListener('click', function () { var d = s.querySelector('.ix-more'); d.hidden = !d.hidden; more.setAttribute('aria-expanded', String(!d.hidden)); });
        });
        if (pending && tries < 4) setTimeout(function () { load(tries + 1); }, 6000);
      }).catch(function () {});
    };
    load(0);
  }

  /* ── Morning brief (Command Center) ── */
  var mb = document.getElementById('intel-morning');
  if (mb) {
    var KIND = { earnings: 'Earnings', mcff: 'M.C.F.F.', thesis: 'Thesis', flag: 'Red flag', catalyst: 'Upcoming' };
    getJSON('/api/intel/morning').then(function (m) {
      var body = mb.querySelector('.ix-mb-body');
      if (!m.ok) throw new Error();
      mb.querySelector('.ix-mb-meta').textContent = m.held + ' holding' + (m.held === 1 ? '' : 's') + ' · ' + m.tickers + ' companies · ' + ago(m.generated_at);
      if (!m.items.length) { body.innerHTML = '<p class="ix-note">Nothing material changed for your companies in the last three days, and no reports in the next week.</p>'; }
      else {
        body.innerHTML = '<ol class="ix-mb-list">' + m.items.map(function (i) {
          return '<li data-kind="' + i.kind + '"><span class="ix-mb-kind">' + KIND[i.kind] + '</span><a href="/fundamentals?ticker=' + encodeURIComponent(i.ticker) + '&tab=mcff">' + esc(i.text) + '</a>' +
            (i.detail ? '<small>' + esc(i.detail) + '</small>' : '') + '<em>' + esc(i.source || '') + (i.at ? ' · ' + esc(ago(i.at)) : '') + '</em></li>';
        }).join('') + '</ol>';
      }
      mb.querySelector('.ix-mb-actions').appendChild(playBtn(m.speech));
    }).catch(function () { mb.querySelector('.ix-mb-body').innerHTML = '<p class="ix-note">Your brief could not load right now.</p>'; });
  }
})();
