(() => {
  const root = document.getElementById('valuation');
  const panel = root?.querySelector('[data-legacy-valuation]');
  if (!panel) return;
  const get = key => panel.querySelector('[data-f="' + key + '"]');
  const dollars = new Intl.NumberFormat('en-US', {style: 'currency', currency: 'USD'});
  const compact = new Intl.NumberFormat('en-US', {style: 'currency', currency: 'USD', notation: 'compact', maximumFractionDigits: 2});
  const price = value => Number.isFinite(value) ? dollars.format(value) : 'Unavailable';
  const pct = value => Number.isFinite(value) ? (value * 100).toFixed(1) + '%' : null;
  const multiple = value => value.toFixed(1) + '×';
  let primary, legacy, loading = false;

  function renderCashFlowCheck() {
    const host = get('cash-flow-check');
    host.replaceChildren();
    host.hidden = primary?.method !== 'fcff';
    if (host.hidden) return;
    const check = primary.cashFlowCheck;
    const add = (tag, text, parent = host) => {
      const node = document.createElement(tag);
      node.textContent = text;
      parent.append(node);
      return node;
    };
    add('h3', 'Historical cash-flow cross-check');
    if (!check) {
      add('p', 'This check needs at least three comparable fiscal year-end prices and positive reported cash flows on the current share basis.');
      return;
    }
    add('strong', price(check.value) + ' per share');
    add('p', multiple(check.multiple) + ' median price-to-free-cash-flow × ' + compact.format(check.normalized_fcf) +
      ' normalized annual free cash flow, divided by current shares. Normalized cash flow applies the ' +
      pct(check.margin) + ' median annual cash margin to trailing revenue.');
    const compare = Number.isFinite(primary.value) ? ' · ' + price(Math.abs(check.value - primary.value)) +
      (check.value >= primary.value ? ' above' : ' below') + ' the primary estimate' : '';
    add('small', multiple(check.low) + '–' + multiple(check.high) + ' historical range' + compare +
      (Number.isFinite(check.current_multiple) ? ' · Market at ' + multiple(check.current_multiple) + ' normalized cash flow' : ''));
    add('p', 'The cross-check uses prices investors historically paid for reported cash flow. The primary DCF reflects the forecast cash flows and discount rate.');
    const details = add('details', '');
    add('summary', 'Fiscal year-end observations', details);
    add('p', check.observations.map(row => row.date + ' · ' + multiple(row.multiple)).join('  |  '), details);
    add('small', 'Sources · SEC annual filings and Yahoo split-adjusted daily closes. The benchmark pairs year-end prices with the fiscal year’s later reported cash flow.', details);
  }

  function render() {
    renderCashFlowCheck();
    const rows = get('methods');
    rows.replaceChildren();
    if (primary) {
      const {assumptions: a, label, value, basis} = primary;
      const inputs = [pct(a.growth) + ' starting growth', pct(a.discount) + ' discount',
        pct(a.terminal) + ' terminal growth', a.years + ' years'];
      if (a.margin != null) inputs.push(pct(a.margin) + ' terminal FCFF margin');
      add((primary.researchOnly ? 'Research estimate · ' : 'Primary · ') + label, value, basis, inputs.join(' · '));
    }
    if (!legacy) return;
    const methods = legacy.methods || [];
    const traditional = methods.find(method => method.key === 'dcf');
    add('Traditional DCF', traditional?.value, 'Free cash flow per share', traditional?.how || 'Comparable cash flow inputs unavailable.');
    add('Blended Estimate', legacy.fair, 'Median of available methods',
      methods.map(m => (m.key === 'dcf' ? 'Traditional DCF' : m.label) + ' ' + price(m.value)).join(' · ') ||
      legacy.note || 'Comparable inputs unavailable.');

    const range = legacy.range;
    if (range) {
      add('Fair value range', null, 'Lowest to highest method', price(range.low) + ' – ' + price(range.high) +
        ' · base ' + price(range.base) + ' · low from ' + (range.low_from || 'a method') +
        ', high from ' + (range.high_from || 'a method') + '. ' + range.note, price(range.low) + ' – ' + price(range.high));
    }
    const pay = legacy.stock_pay;
    if (pay) {
      add('Stock pay check', null, 'Stock-based compensation vs free cash flow', pay.line +
        (pay.owner_value ? ' · value after stock pay ' + price(pay.owner_value) : '') +
        '. Shown for information; the fair price above is unchanged.', pay.line);
    }

    function add(label, value, basis, inputs, display) {
      const row = document.createElement('article');
      for (const [tag, text] of [['h3', label], ['strong', display || price(value)], ['small', basis], ['p', inputs]]) {
        const part = document.createElement(tag);
        part.textContent = text;
        row.append(part);
      }
      rows.append(row);
    }
  }

  async function load() {
    if (legacy || loading) return;
    loading = true;
    get('retry').hidden = true;
    get('compare-status').textContent = 'Loading the comparison models…';
    try {
      const url = root.dataset.api.replace('__T__', encodeURIComponent(root.dataset.ticker));
      const response = await fetch(url + '?comparison=1', {cache: 'no-store'});
      const data = await response.json();
      if (!response.ok || !data.ok) throw new Error();
      legacy = data;
      render();
      get('compare-status').textContent = 'Comparison methods use their own default assumptions and financial inputs.';
    } catch {
      get('compare-status').textContent = 'Comparison methods are temporarily unavailable.';
      get('retry').hidden = false;
    } finally {
      loading = false;
    }
  }

  root.addEventListener('primary-valuation', event => {
    primary = event.detail;
    if (panel.open) render();
  });
  panel.addEventListener('toggle', () => {
    if (panel.open) {
      render();
      load();
    }
  });
  get('retry').addEventListener('click', load);
  if (panel.open) load();
})();
