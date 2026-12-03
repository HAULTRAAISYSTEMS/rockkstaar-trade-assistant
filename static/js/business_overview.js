(() => {
  const decimal = new Intl.NumberFormat('en-US', {maximumFractionDigits: 2});
  const compact = new Intl.NumberFormat('en-US', {notation: 'compact', maximumFractionDigits: 2});
  const percent = new Intl.NumberFormat('en-US', {style: 'percent', maximumFractionDigits: 1});
  const format = (value, formatter) => Number.isFinite(value) ? formatter.format(value) : '—';

  window.renderBusinessOverview = (root, {description, history, notes}, mcffLink) => {
    const previousLimit = root.querySelector('select')?.value || '10';
    const historyOpen = root.querySelector('details')?.open || false;
    const headings = ['Fiscal year end', 'Revenue', 'Free cash flow margin', 'Free cash flow per share'];
    const rows = history?.rows || [];
    const fields = [['revenue', compact], ['margin', percent], ['per_share', decimal]];
    root.replaceChildren();
    root.classList.add('business-overview');
    const element = (name, text, parent = root) => {
      const node = document.createElement(name);
      if (text) node.textContent = text;
      parent.append(node);
      return node;
    };

    element('h3', 'What does the company do?');
    element('p', description || 'A sourced company description is unavailable.');
    if (description) element('small', 'Source · Tradestaar company profile');
    const questions = element('div');
    questions.className = 'business-questions';
    const moat = element('article', null, questions);
    element('h3', 'Why do customers choose it?', moat);
    element('p', notes?.moat?.evidence || 'No confirmed moat evidence is saved. Review switching costs, product advantages and customer retention in M.C.F.F.', moat);
    if (notes?.moat?.evidence) element('small', 'Your M.C.F.F. moat research', moat);
    else showObservations('moat', moat);

    const progress = element('article', null, questions);
    element('h3', 'Is the business getting better?', progress);
    const latest = rows[0];
    if (latest?.change) {
      const summary = element('ul', null, progress);
      ['Revenue', 'Cash flow margin', 'Cash flow per share'].forEach((label, index) => {
        const [key] = fields[index];
        const value = latest.change[key];
        const movement = value == null ? 'comparison unavailable' : value > 0 ? 'improved' : value < 0 ? 'declined' : 'flat';
        const prior = rows[1][key];
        let detail = '';
        if (value != null) {
          if (key === 'margin') detail = ' · ' + (value * 100).toFixed(1) + ' pp';
          else if (prior > 0) detail = ' · ' + format(value / prior, percent);
          else if (key === 'per_share') detail = ' · ' + format(prior, decimal) + ' → ' + format(latest[key], decimal);
        }
        element('li', label + ' ' + movement + detail, summary);
      });
      element('small', rows[1].date + ' → ' + latest.date, progress);
    } else {
      element('p', 'Two consecutive reported fiscal years are needed to compare progress.', progress);
    }

    const future = element('article', null, questions);
    element('h3', 'Can it stay strong for 10–20 years?', future);
    element('p', notes?.future?.evidence || 'No confirmed long-term thesis is saved. Look at whether its customers will still need the product and how the company can keep growing.', future);
    if (notes?.future?.evidence) element('small', 'Your M.C.F.F. future research', future);
    else showObservations('future', future);
    const risk = notes?.future?.risks || notes?.moat?.risks;
    element('p', risk ? 'What would change the thesis? ' + risk :
      'What would change the thesis? Record which loss of customers, pricing power or cash generation would make you reassess.', future);
    const link = element('a', 'Open M.C.F.F. evidence →', future);
    link.href = mcffLink;

    function showObservations(key, parent) {
      const observations = notes?.[key]?.observations || [];
      if (!observations.length) return;
      element('small', 'Signals from reported financials', parent);
      const list = element('ul', null, parent);
      observations.forEach(observation => element('li', observation, list));
    }

    if (!rows.length) return;
    const historyPanel = element('details');
    historyPanel.open = historyOpen;
    element('summary', 'Fiscal-year track record · ' + rows.length + ' reported', historyPanel);
    const label = element('label', 'History window', historyPanel);
    const select = element('select', null, label);
    for (const limit of [10, 20]) {
      const option = element('option', limit + ' fiscal years', select);
      option.value = limit;
    }
    select.value = previousLimit;
    const coverage = element('p', null, historyPanel);
    const scroll = element('div', null, historyPanel);
    scroll.className = 'business-history-scroll';
    scroll.tabIndex = 0;
    scroll.setAttribute('role', 'region');
    scroll.setAttribute('aria-label', 'Reported fiscal years');
    const table = element('table', null, scroll);
    const head = table.createTHead().insertRow();
    headings.forEach(heading => { element('th', heading, head).scope = 'col'; });
    const body = table.createTBody();

    function renderRows() {
      body.replaceChildren();
      const limit = Number(select.value);
      const latestYear = Number(rows[0].date.slice(0, 4));
      const selected = rows.filter(r => latestYear - Number(r.date.slice(0, 4)) < limit).slice(0, limit);
      coverage.textContent = 'Showing ' + selected.length + ' of the requested ' + limit +
        ' fiscal years · ' + history.source + ' · ' + (history.currency || 'reporting currency') +
        '. Per-share figures use comparable diluted shares when available.';
      for (const row of selected) {
        const tr = body.insertRow();
        element('th', row.date, tr).scope = 'row';
        for (const [key, formatter] of fields) {
          const value = format(row[key], formatter);
          const change = row.change?.[key];
          const cell = element('td', value, tr);
          if (Number.isFinite(change) && change !== 0) {
            const direction = element('small', change > 0 ? '↑ vs prior year' : '↓ vs prior year', cell);
            direction.className = change > 0 ? 'business-up' : 'business-down';
          }
        }
      }
    }

    select.addEventListener('change', renderRows);
    renderRows();
  };
})();
