(() => {
  const root = document.getElementById('valuation');
  const panel = root?.querySelector('[data-legacy-valuation]');
  if (!panel) return;
  const get = key => panel.querySelector('[data-f="' + key + '"]');
  const dollars = new Intl.NumberFormat('en-US', {style: 'currency', currency: 'USD'});
  const price = value => Number.isFinite(value) ? dollars.format(value) : 'Unavailable';
  const pct = value => Number.isFinite(value) ? (value * 100).toFixed(1) + '%' : null;
  let primary, legacy, loading = false;

  function render() {
    const rows = get('methods');
    rows.replaceChildren();
    if (primary) {
      const {assumptions: a, label, value, basis} = primary;
      const inputs = [pct(a.growth) + ' starting growth', pct(a.discount) + ' discount',
        pct(a.terminal) + ' terminal growth', a.years + ' years'];
      if (a.margin != null) inputs.push(pct(a.margin) + ' terminal FCFF margin');
      add('Primary · ' + label, value, basis, inputs.join(' · '));
    }
    if (!legacy) return;
    const methods = legacy.methods || [];
    const traditional = methods.find(method => method.key === 'dcf');
    add('Traditional DCF', traditional?.value, 'Free cash flow per share', traditional?.how || 'Comparable cash flow inputs unavailable.');
    add('Blended Estimate', legacy.fair, 'Median of available methods',
      methods.map(m => (m.key === 'dcf' ? 'Traditional DCF' : m.label) + ' ' + price(m.value)).join(' · ') ||
      legacy.note || 'Comparable inputs unavailable.');

    function add(label, value, basis, inputs) {
      const row = document.createElement('article');
      for (const [tag, text] of [['h3', label], ['strong', price(value)], ['small', basis], ['p', inputs]]) {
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
