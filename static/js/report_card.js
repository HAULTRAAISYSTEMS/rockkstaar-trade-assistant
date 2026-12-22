/* Company Report Card (report_card.py). Renders the filing-based card the
   Research page already loaded, then fetches /api/report-card/<ticker> once
   for the price quadrant and peers and re-renders. Study mode (remembered
   per browser) shows what each number means and what good looks like. */
(() => {
  const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[c]));
  const store = {get(k) { try { return localStorage.getItem(k); } catch (_) { return null; } },
                 set(k, v) { try { localStorage.setItem(k, v); } catch (_) {} }};
  const full = {};          // ticker -> card with quadrant + peers
  const asked = {};

  function spark(points, relative) {
    const v = points.map(p => p.v).filter(x => Number.isFinite(x));
    if (v.length < 2) return '';
    const max = Math.max(...v.map(Math.abs)) || 1, w = 100 / points.length;
    const lo = Math.min(...v), span = (Math.max(...v) - lo) || 1;
    const bars = points.map((p, i) => {
      if (!Number.isFinite(p.v)) return '';
      // relative: the change is the story (share counts), so scale min→max.
      const h = relative ? 6 + (p.v - lo) / span * 20 : Math.max(2, Math.abs(p.v) / max * 26), neg = !relative && p.v < 0;
      return `<rect x="${(i * w + w * 0.15).toFixed(2)}" y="${neg ? 28 : 28 - h}" width="${(w * 0.7).toFixed(2)}" height="${h.toFixed(1)}" class="${neg ? 'neg' : ''}"><title>${esc(p.year)}</title></rect>`;
    }).join('');
    return `<svg class="rc-spark" viewBox="0 0 100 56" preserveAspectRatio="none" aria-hidden="true"><line x1="0" x2="100" y1="28" y2="28"/>${bars}</svg>`;
  }

  function learn(key, card) {
    const L = (card.learn || {})[key];
    return L ? `<div class="rc-learn"><p>${esc(L[0])}</p><p><b>Good looks like:</b> ${esc(L[1])}</p></div>` : '';
  }

  function growthTile(key, card) {
    const g = card.growth[key] || {};
    const label = card.labels[key];
    if (!g.available) return `<article class="rc-tile is-na"><h4>${esc(label)}</h4><p>${esc(g.reason || 'Not enough years in the filings.')}</p>${learn(key, card)}</article>`;
    return `<article class="rc-tile tone-${esc(g.tone)}">
      <h4>${esc(label)} <em>${esc(g.label)}</em></h4>
      <div class="rc-ups"><strong>${g.ups}</strong><span>of ${g.of} years up</span></div>
      ${spark(g.spark)}
      <dl><div><dt>Last year</dt><dd>${esc(g.yoy_fmt)}</dd></div><div><dt>3 yr/yr</dt><dd>${esc(g.cagr3_fmt)}</dd></div>
          <div><dt>5 yr/yr</dt><dd>${esc(g.cagr5_fmt)}</dd></div><div><dt>10 yr/yr</dt><dd>${esc(g.cagr10_fmt)}</dd></div></dl>
      ${g.negative_now ? '<p class="rc-note">Negative in the latest year — growth rates can\'t be measured from a loss.</p>' : ''}
      ${g.note ? `<p class="rc-note">⚠ ${esc(g.note)}</p>` : ''}
      <small>FY${esc(g.first)}–FY${esc(g.last)} · SEC filings</small>
      ${learn(key, card)}
    </article>`;
  }

  function dots(row, label) {
    if (!row || !row.length) return `<div class="rc-dots"><b>${esc(label)}</b><span class="rc-muted">Quarterly filings not available</span></div>`;
    return `<div class="rc-dots"><b>${esc(label)}</b><ol>${row.map(d =>
      `<li class="${d.up ? 'up' : 'down'}" title="${esc(d.label + ': ' + d.change_fmt + ' vs a year earlier' + (d.derived ? ' (Q4 derived: full year less three quarters)' : ''))}"><i></i><span>${esc(d.label)}</span></li>`).join('')}</ol>
      <small>${row.filter(d => d.up).length} of ${row.length} up</small></div>`;
  }

  function sharesHtml(card) {
    const s = card.shares || {};
    if (!s.available) return `<p class="rc-muted">${esc(s.text || 'Share counts unavailable.')}</p>`;
    const cell = (label, value, sub) => `<div><dt>${esc(label)}</dt><dd>${esc(value)}</dd>${sub ? `<small>${esc(sub)}</small>` : ''}</div>`;
    return `<div class="rc-shares tone-${esc(s.tone || 'mid')}">
      <div class="rc-shares-top"><b>${esc(s.verdict || '')}</b>${s.spark ? spark(s.spark, true) : ''}</div>
      <dl>${s.market_cap_fmt ? cell('Market cap', s.market_cap_fmt, s.market_cap_note) : ''}${s.now_fmt ? cell('Shares outstanding', s.now_fmt, 'as of ' + s.as_of + (s.classes > 1 ? ' · ' + s.classes + ' share classes' : '')) : ''}
        ${s.diluted_fmt ? cell('Diluted (FY' + s.diluted_year + ')', s.diluted_fmt, 'incl. options & convertibles') : ''}
        ${s.chg1_fmt ? cell('Last year', s.chg1_fmt) : ''}${s.chg5_fmt ? cell('5 yrs', s.chg5_fmt) : ''}${s.total10_fmt ? cell('10 yrs total', s.total10_fmt) : ''}</dl>
      <small>Split-adjusted diluted shares from SEC annual reports; shares outstanding from the latest filing's cover page.</small>
      ${learn('shares', card)}</div>`;
  }

  function checkRow(c, card, study) {
    const dot = c.available ? (c.points === 2 ? '●●' : c.points === 1 ? '●○' : '○○') : '–';
    return `<li class="rc-check ${c.available ? 'tone-' + c.tone : 'is-na'}"><details${study ? ' open' : ''}>
      <summary><i aria-hidden="true">${dot}</i><b>${esc(c.label)}</b><strong>${esc(c.value)}</strong></summary>
      <div class="rc-check-more"><p>${esc(c.text)}</p>${c.used ? `<small>${esc(c.used)}</small>` : ''}${learn(c.key, card)}</div></details></li>`;
  }

  // Short on purpose: one strip of dots, what fails first with one line each, the
  // passes folded away. Tap a line for the numbers behind it.
  function checksHtml(card) {
    const study = store.get('rc-study') === '1';
    const all = card.checks || [];
    const kind = c => !c.available ? 'na' : c.tone === 'good' ? 'good' : c.tone === 'bad' ? 'bad' : 'mid';
    const by = {bad: [], mid: [], good: [], na: []};
    all.forEach(c => by[kind(c)].push(c));
    const list = rows => `<ul class="rc-checks">${rows.map(c => checkRow(c, card, study)).join('')}</ul>`;
    const words = {bad: 'fail', mid: 'mixed', good: 'pass', na: 'not available'};
    const tally = Object.keys(words).filter(k => by[k].length).map(k => `<b class="${k}">${by[k].length} ${words[k]}</b>`).join(' · ');
    const strip = all.map(c => `<span class="s ${kind(c)}" title="${esc(c.label)}"></span>`).join('');
    const attention = by.bad.concat(by.mid);
    const group = (rows, text, cls) => rows.length ? `<details class="rc-group ${cls}"${study ? ' open' : ''}><summary>${text}</summary>${list(rows)}</details>` : '';
    return `<div class="rc-strip" role="img" aria-label="${esc(tally.replace(/<[^>]+>/g, ''))}">${strip}</div><p class="rc-tally">${tally}</p>
      ${attention.length ? `<p class="rc-sub">Needs attention</p>${list(attention)}` : '<p class="rc-ok">✓ Every check that could be run passes.</p>'}
      ${group(by.good, `${by.good.length} passing`, 'is-pass')}${group(by.na, `${by.na.length} not available`, 'is-na')}`;
  }

  // Today's price on a line against the good price and the fair value. Dashed when
  // the levels are a research estimate rather than a verified entry.
  function rulerHtml(q) {
    const r = q.ruler;
    if (!r) return q.price === 'unclear' ? '<p class="rc-muted rc-ruler-none">No fair value yet, so there is no good price to mark. The row above shows only the quality.</p>' : '';
    const lo = Math.min(r.price, r.good) * 0.9, hi = Math.max(r.price, r.fair) * 1.1, span = (hi - lo) || 1;
    const at = v => Math.max(0, Math.min(100, (v - lo) / span * 100)).toFixed(1);
    const label = {good: 'In the good-price zone', fair: 'Near fair value', high: 'Above fair value'}[r.where];
    // Labels near the ends hang inward so they never run off the card; two close ticks stack at different heights.
    const edge = v => (+at(v) < 14 ? ' edge-l' : +at(v) > 86 ? ' edge-r' : '');
    const lift = (at(r.fair) - at(r.good)) < 24 ? 1 : 0;
    return `<div class="rc-ruler ${r.verified ? 'is-verified' : 'is-research'} where-${esc(r.where)}" role="img" aria-label="${esc(label + ': ' + r.price_fmt + ' against fair value ' + r.fair_fmt)}">
      <div class="rc-ruler-head"><b>${esc(label)}</b><small>${esc(r.gap_fmt)}</small></div>
      <div class="rc-ruler-stage" style="--lift:${lift}"><div class="rc-ruler-track"><i class="z-good" style="left:0;width:${at(r.good)}%"></i><i class="z-fair" style="left:${at(r.good)}%;width:${(at(r.fair) - at(r.good)).toFixed(1)}%"></i><i class="z-high" style="left:${at(r.fair)}%;right:0"></i>
        <span class="tick${edge(r.good)}" style="left:${at(r.good)}%;--lift:0"><em>Good price</em><u>${esc(r.good_fmt)}</u></span>
        <span class="tick${edge(r.fair)}" style="left:${at(r.fair)}%;--lift:${lift}"><em>Fair value</em><u>${esc(r.fair_fmt)}</u></span>
        <span class="pin${edge(r.price)}" style="left:${at(r.price)}%"><em>Today</em><u>${esc(r.price_fmt)}</u></span></div></div>
      <small class="rc-ruler-note">${r.verified ? 'Good price is the verified entry ceiling.' : `Research levels: fair value from the models, good price = fair value less a ${esc(r.margin_fmt || '25%')} margin of safety. Not a verified buy price.`}</small>
    </div>`;
  }

  function quadrantHtml(card) {
    const q = card.quadrant || {};
    if (!q.available) return `<p class="rc-muted">${esc(q.text || 'Loading the price zone…')}</p>`;
    const rows = ['great', 'okay', 'weak'], cols = ['good', 'fair', 'high'];
    const rl = {great: 'Great (A–B)', okay: 'Average (C)', weak: 'Weak (D–F)'}, cl = {good: 'Good price', fair: 'Fair price', high: 'Pricey'};
    const grid = `<div class="rc-quad" role="img" aria-label="${esc(q.title)}"><span></span>${cols.map(c => `<span class="h">${cl[c]}</span>`).join('')}` +
      rows.map(r => `<span class="h r">${rl[r]}</span>` + cols.map(c => {
        const here = r === q.quality && c === q.price, hint = !here && r === q.quality && q.price === 'unclear' && c === q.price_hint;
        return `<span class="cell ${here ? 'is-here' : hint ? 'is-hint' : ''} q-${r}-${c}" ${hint ? 'title="Research estimate, not a verified buy price"' : ''}>${here ? '●' : hint ? '◌' : ''}</span>`;
      }).join('')).join('') + '</div>';
    return `${rulerHtml(q)}<div class="rc-quad-wrap">${grid}<div><b class="tone-${esc(q.tone)}">${esc(q.title)}</b>${q.cents_fmt ? `<p class="rc-cents"><strong>${esc(q.cents_fmt)}</strong> per $1 of fair value · ${esc(q.discount_fmt)}</p>` : ''}<p>${esc(q.text)}</p>
      <small>Price zone: ${esc(q.zone_label || '')}${q.basis ? ' · ' + esc(q.basis) : ''}${q.caveat ? ' · ' + esc(q.caveat) : ''}</small>
      ${confidenceHtml(q.confidence)}</div></div>`;
  }

  function confidenceHtml(c) {
    if (!c) return '';
    const methods = (c.methods || []).map(m => `${esc(m.name)} ${esc(m.fair_fmt)}`).join(' · ');
    return `<div class="rc-conf conf-${esc(c.level)}"><b>${esc(c.label)}</b>${methods ? `<small>Fair value by method: ${methods}</small>` : ''}
      ${(c.reasons || []).length ? `<ul>${c.reasons.map(r => `<li>${esc(r)}</li>`).join('')}</ul>` : '<small>Two methods agree; no data cautions.</small>'}</div>`;
  }

  function flagsHtml(card) {
    if (!card.flags.length) return `<p class="rc-ok">✓ No red flags. Checked: receivables vs sales, three-year margin trend, debt vs profit, share-count growth, profit vs cash.</p>`;
    return `<ul class="rc-flags">${card.flags.map(f => `<li class="${f.severity === 'watch' ? 'is-watch' : ''}"><b>${f.severity === 'watch' ? '◔ Watch:' : '⚑'} ${esc(f.title)}</b><p>${esc(f.text)}</p><div class="rc-learn"><p>${esc(f.learn)}</p></div></li>`).join('')}</ul>`;
  }

  function peersHtml(card) {
    const p = card.peers;
    if (!p) return `<p class="rc-muted">Loading industry peers…</p>`;
    if (!p.available) return `<p class="rc-muted">${esc(p.text)}</p>`;
    return `<div class="rc-peers" role="region" aria-label="Peer comparison" tabindex="0"><table><thead><tr><th>Company</th>${p.fields.map(f => `<th>${esc(f.label)}</th>`).join('')}</tr></thead><tbody>` +
      p.rows.map((r, i) => `<tr class="${i ? '' : 'is-self'}"><th>${esc(r.ticker)}</th>${p.fields.map(f => `<td${f.key === 'net' && r.oneoff ? ` title="${esc(r.oneoff)}"` : ''}>${esc(r[f.key + '_fmt'])}</td>`).join('')}</tr>`).join('') +
      `</tbody>${Object.keys(p.ranks).length ? `<tfoot><tr><th>Rank</th>${p.fields.map(f => `<td>${esc(p.ranks[f.key] || '')}</td>`).join('')}</tr></tfoot>` : ''}</table></div>
      <small>${esc(p.source)} · rank 1 = best (lowest for debt)${p.note ? ' · ' + esc(p.note) : ''}</small>`;
  }

  function html(card) {
    const g = card.grade || {};
    const study = store.get('rc-study') === '1';
    return `<div class="rc-card${study ? ' rc--study' : ''}">
      <header class="rc-head">
        <div class="rc-grade grade-${esc(g.letter || 'na')}" title="${esc(g.available ? g.score_fmt + ' / 100 from ' + g.used + ' of ' + g.of + ' checks' : g.text)}"><span>${esc(g.letter || '—')}</span><small>Quality</small></div>
        <div class="rc-title"><span class="rc-kicker">Company report card</span><h3>${esc(card.headline)}</h3>
          <p>${esc(g.available ? g.text + ' — ' + g.score_fmt + '/100 from ' + g.used + ' checks' : g.text || '')}</p>
          ${card.business_note ? `<p class="rc-note">${esc(card.business_note)}</p>` : ''}
          ${card.source_note ? `<p class="rc-note">ⓘ ${esc(card.source_note)}</p>` : ''}</div>
        <button type="button" class="rc-study-btn" aria-pressed="${study}">📖 Study mode</button>
      </header>
      ${card.partial ? `<p class="rc-partial">${esc(card.partial)}</p>` : ''}
      <section><h4 class="rc-h">Is it growing year over year?</h4><div class="rc-tiles">${['revenue', 'eps', 'fcf_ps'].map(k => growthTile(k, card)).join('')}</div>
        <div class="rc-qtr">${dots(card.dots.revenue, 'Sales · last 8 quarters vs a year earlier')}${dots(card.dots.net_income, 'Profit · last 8 quarters vs a year earlier')}${learn('quarters', card)}</div></section>
      <section id="rc-shares"><h4 class="rc-h">How many shares? Buybacks or dilution?</h4>${sharesHtml(card)}</section>
      <div class="rc-split">
        <section><h4 class="rc-h">Is it a good company? <em>Grade ${esc(g.letter || '—')}</em></h4><div class="rc-checkblock">${checksHtml(card)}</div></section>
        <section><h4 class="rc-h">Good company vs good price</h4>${quadrantHtml(card)}
          <h4 class="rc-h">Red flags</h4>${flagsHtml(card)}</section>
      </div>
      <section id="rc-peers"><h4 class="rc-h">Against its industry peers</h4>${peersHtml(card)}</section>
      <p class="rc-foot">From the company's SEC filings (per-share figures split-adjusted). A starting point for research, not a buy or sell signal.</p>
    </div>`;
  }

  function paint(node, card) {
    node.innerHTML = html(card);
    node.querySelector('.rc-study-btn')?.addEventListener('click', e => {
      const on = store.get('rc-study') !== '1';
      store.set('rc-study', on ? '1' : '0');
      node.querySelector('.rc-card').classList.toggle('rc--study', on);
      node.querySelectorAll('.rc-checkblock details').forEach(d => { d.open = on; });
      e.currentTarget.setAttribute('aria-pressed', String(on));
    });
  }

  window.renderReportCard = (node, card, ticker) => {
    if (!node) return;
    if (full[ticker]) { if (!node.querySelector('.rc-card[data-full]')) { paint(node, full[ticker]); node.querySelector('.rc-card')?.setAttribute('data-full', ''); } return; }
    if (!card) { if (!node.innerHTML) node.innerHTML = '<p class="rc-muted">Loading the report card…</p>'; return; }
    if (!card.available) { node.innerHTML = `<p class="rc-muted">${esc(card.reason || 'Report card unavailable.')}</p>`; return; }
    if (!node.querySelector('.rc-card')) paint(node, card);
    if (asked[ticker]) return;
    asked[ticker] = true;
    fetch('/api/report-card/' + encodeURIComponent(ticker), {cache: 'no-store'})
      .then(r => r.ok ? r.json() : null)
      .then(d => {
        if (d && d.available) { full[ticker] = d; paint(node, d); node.querySelector('.rc-card')?.setAttribute('data-full', ''); }
        else { card.quadrant = {available: false, text: 'Price zone unavailable right now.'}; card.peers = {available: false, text: 'Peers unavailable right now.'}; paint(node, card); }
      })
      .catch(() => { card.quadrant = {available: false, text: 'Price zone unavailable right now.'}; card.peers = {available: false, text: 'Peers unavailable right now.'}; paint(node, card); });
  };
})();
