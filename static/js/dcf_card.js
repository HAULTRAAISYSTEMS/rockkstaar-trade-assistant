/* Research page DCF card: bear / base / bull from the intrinsic-value engine,
   a discount × terminal-growth sensitivity heatmap coloured against today's
   price, and the reverse-DCF check. Every cell is tappable (inspect.js).
   Loads when scrolled into view — the engine is the page's heaviest call. */
(function () {
  'use strict';
  var slot = document.getElementById('dcf-slot');
  if (!slot) return;
  var ticker = slot.getAttribute('data-ticker');
  var url = '/api/wealth/intrinsic/' + encodeURIComponent(ticker);
  function el(tag, cls, text) { var n = document.createElement(tag); if (cls) n.className = cls; if (text != null) n.textContent = text; return n; }
  function pct(v, d) { return v == null ? '—' : (v * 100).toFixed(d == null ? 1 : d) + '%'; }
  function money(v) { return v == null ? '—' : '$' + Number(v).toLocaleString('en-US', {minimumFractionDigits: 2, maximumFractionDigits: 2}); }
  function tone(v, price) {
    if (v == null || !price) return 'na';
    var r = v / price;
    return r >= 1.25 ? 'deep' : r >= 1.0 ? 'up' : r >= 0.8 ? 'near' : 'down';
  }
  function inspect(btn, data) { btn.setAttribute('data-inspect', JSON.stringify(data)); }
  function render(d) {
    var m = d.model || {};
    slot.textContent = '';
    var head = el('div', 'dcf-head');
    var h = el('div'); h.appendChild(el('span', 'vz-kicker', 'Discounted cash flow · ' + ((m.inputs || {}).method_label || m.method || '')));
    var confidence = m.confidence || {};
    var researchOnly = !['medium', 'high'].includes(confidence.level);
    h.appendChild(el('h3', 'dcf-title', researchOnly ? 'Cash-flow scenarios for research' : 'What the cash flows are worth'));
    head.appendChild(h);
    var edit = el('a', 'vz-btn', 'Edit assumptions →'); edit.href = '/wealth/valuation?ticker=' + encodeURIComponent(ticker);
    head.appendChild(edit);
    slot.appendChild(head);
    var inputs = m.inputs || {};
    if (!m.available) {
      slot.appendChild(el('p', 'vz-note', d.refreshing_financials ? 'Refreshing filed financials for ' + ticker + '…' :
        'Pending valuation inputs: ' + ((inputs.missing || []).join(' · ') || 'verified financials') + '.'));
      return;
    }
    var quote = m.quote || {};
    var price = quote.current && !researchOnly ? quote.price : null;
    slot.appendChild(el('p', 'vz-note', 'Model ' + (m.version || '—') + ' · ' + (confidence.level || 'unknown') +
      ' confidence' + (quote.as_of ? ' · quote ' + quote.as_of : '')));
    if (d.refreshing_financials) slot.appendChild(el('p', 'vz-note', 'Refreshing the filing inputs. Showing the current research scenarios.'));
    if (researchOnly && confidence.reasons && confidence.reasons.length) {
      slot.appendChild(el('p', 'vz-note', confidence.reasons.join('. ') + '.'));
    }
    var sc = el('div', 'dcf-scen');
    ['bear', 'base', 'bull'].forEach(function (k) {
      var s = (m.scenarios || {})[k]; if (!s) return;
      var a = s.assumptions || {};
      var b = el('button', 'dcf-scen__item dcf-scen--' + k); b.type = 'button';
      b.appendChild(el('small', null, k.charAt(0).toUpperCase() + k.slice(1) + ' case'));
      b.appendChild(el('b', null, money(s.value)));
      var up = price && s.value != null ? s.value / price - 1 : null;
      if (up != null) b.appendChild(el('em', up > 0 ? 'is-pos' : 'is-neg',
        (up > 0 ? '+' : '') + pct(up, 0) + ' vs quote'));
      b.appendChild(el('span', 'dcf-scen__a', 'growth ' + pct(a.growth) + (a.margin != null ? ' · target cash margin ' + pct(a.margin) : '') + ' · discount ' + pct(a.discount) + ' · terminal ' + pct(a.terminal) + ' · ' + a.years + ' yrs'));
      inspect(b, {title: k + ' case DCF value', formula: m.method === 'fcff'
          ? '(Present value of forecast FCFF and terminal FCFF + modeled net non-operating assets) ÷ shares'
          : (m.method === 'residual_income' ? 'book value + Σ (ROE − cost of equity) × book ÷ (1+r)^t + terminal' : 'Σ dividends ÷ (1+r)^t + terminal'),
        inputs: ['starting growth ' + pct(a.growth), a.margin != null ? 'target cash margin ' + pct(a.margin) : '', 'discount rate ' + pct(a.discount),
                 'terminal growth ' + pct(a.terminal), a.years + '-year forecast', 'shares ' + (inputs.shares ? Number(inputs.shares).toLocaleString() : '—'),
                 inputs.sbc != null ? 'stock pay subtracted: ' + money(inputs.sbc) : ''],
        source: inputs.filing_url ? 'SEC filing ' + inputs.filing_url : 'Filed financials', date: inputs.period_end ? 'Period ending ' + inputs.period_end + (inputs.filed ? ', filed ' + inputs.filed : '') : '',
        limits: (inputs.notes || []).join(' ')});
      sc.appendChild(b);
    });
    slot.appendChild(sc);
    var base = (m.scenarios || {}).base;
    if (m.method === 'fcff' && base && base.enterprise_value != null && base.equity_value != null) {
      var bridge = el('details', 'bt-study');
      bridge.appendChild(el('summary', null, 'What drives the base estimate'));
      if (inputs.fcff != null) {
        bridge.appendChild(el('p', 'vz-note',
          'Trailing cash flow after capital spending: ' + money(inputs.fcf) +
          ' · starting cash flow after stock pay and financing adjustments: ' + money(inputs.fcff)));
      }
      bridge.appendChild(el('p', 'vz-note',
        'Present value of operating cash flows: ' + money(base.enterprise_value) +
        ' · modeled cash, investments and claims, net: ' + money(base.equity_value - base.enterprise_value) +
        ' · equity value: ' + money(base.equity_value)));
      slot.appendChild(bridge);
    }
    var sens = m.sensitivity || {};
    if (sens.rows && sens.rows.length) {
      var sensitivityPanel = el('details', 'bt-study');
      sensitivityPanel.appendChild(el('summary', null, 'Discount-rate sensitivity'));
      if (price != null) sensitivityPanel.open = true;
      slot.appendChild(sensitivityPanel);
      sensitivityPanel.appendChild(el('span', 'vz-kicker', 'Sensitivity · base case, value per share' + (price ? ' vs today ' + money(price) : '')));
      var wrap = el('div', 'dcf-heat-wrap'); wrap.tabIndex = 0;
      var t = el('table', 'dcf-heat');
      var tr = el('tr'); tr.appendChild(el('th', null, 'Discount ↓ / Terminal →'));
      (sens.terminal || []).forEach(function (g) { tr.appendChild(el('th', null, pct(g))); });
      var thead = el('thead'); thead.appendChild(tr); t.appendChild(thead);
      var tb = el('tbody');
      sens.rows.forEach(function (r) {
        var row = el('tr'); row.appendChild(el('th', null, pct(r.discount)));
        r.values.forEach(function (v, i) {
          var td = el('td', 'heat-' + tone(v, price));
          var b = el('button', null, money(v)); b.type = 'button';
          inspect(b, {title: 'Base case at ' + pct(r.discount) + ' discount, ' + pct(sens.terminal[i]) + ' terminal growth',
                      formula: 'Base assumptions with the selected discount rate and terminal growth', inputs: ['value ' + money(v), price && v != null ? (v / price - 1 > 0 ? '+' : '') + pct(v / price - 1, 0) + ' vs today' : ''],
                      limits: 'Small changes in the discount rate or terminal growth move the value a lot — that is the point of this table.'});
          td.appendChild(b); row.appendChild(td);
        });
        tb.appendChild(row);
      });
      t.appendChild(tb); wrap.appendChild(t); sensitivityPanel.appendChild(wrap);
      if (price != null) sensitivityPanel.appendChild(el('p', 'vz-note dcf-legend', 'Green: value above today’s price (darker = 25%+ above). Amber: within 20% below. Red: more than 20% below.'));
    }
    var rc = m.reverse_check;
    if (rc && !researchOnly) {
      slot.appendChild(el('p', 'dcf-reverse tone-' + rc.tone, 'Reverse DCF: today’s price implies ' + pct(rc.implied) + ' a year over ' + rc.years +
        ' years. ' + rc.verdict + (rc.historical != null ? ' (median historical ' + pct(rc.historical) + ').' : '.')));
    }
    var lim = (inputs.notes || []).concat(m.notes || []).filter(function (n, i, a) { return n && a.indexOf(n) === i; });
    // Notes come from the inputs and the model, and often repeat sentence for sentence.
    var seen = {}, sentences = [];
    lim.join(' ').split(/(?<=\.)\s+/).forEach(function (x) { var k = x.trim().toLowerCase(); if (k && !seen[k]) { seen[k] = 1; sentences.push(x.trim()); } });
    if (sentences.length) slot.appendChild(el('p', 'vz-note', 'Model limits: ' + sentences.join(' ')));
  }
  function checkForFilings(remaining) {
    if (!remaining) return;
    setTimeout(function () {
      fetch(url + '?coverage=1', {credentials: 'same-origin', cache: 'no-store'})
        .then(function (r) { return r.ok ? r.json() : {}; })
        .then(function (coverage) { if (coverage.refreshed) load(); else checkForFilings(remaining - 1); })
        .catch(function () { checkForFilings(remaining - 1); });
    }, 10000);
  }
  function load() {
    slot.innerHTML = '<p class="vz-note">Running the DCF…</p>';
    fetch(url, {credentials: 'same-origin', headers: {Accept: 'application/json'}})
      .then(function (r) { return r.ok ? r.json() : null; })
      .then(function (d) { if (d && d.ok) { render(d); document.dispatchEvent(new Event('tradestaar:intrinsic-ready')); if (d.refreshing_financials) checkForFilings(6); } else slot.innerHTML = '<p class="vz-note">The DCF is unavailable right now.</p>'; })
      .catch(function () { slot.innerHTML = '<p class="vz-note">The DCF is unavailable right now.</p>'; });
  }
  if ('IntersectionObserver' in window) {
    var io = new IntersectionObserver(function (es) { if (es.some(function (e) { return e.isIntersecting; })) { io.disconnect(); load(); } }, {rootMargin: '300px'});
    io.observe(slot);
  } else load();
})();
