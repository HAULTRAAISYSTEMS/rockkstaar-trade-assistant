(() => {
  const decimal = new Intl.NumberFormat('en-US', {maximumFractionDigits: 2});
  const compact = new Intl.NumberFormat('en-US', {notation: 'compact', maximumFractionDigits: 2});
  const percent = new Intl.NumberFormat('en-US', {style: 'percent', maximumFractionDigits: 1});
  const format = (value, formatter) => Number.isFinite(value) ? formatter.format(Math.abs(value) < 1e-9 ? 0 : value).replace(/^-0(\.0+)?(%?)$/, '0$1$2') : '—';

  window.renderBusinessOverview = (root, {description, history, notes}, mcffLink) => {
    const previousLimit = root.querySelector('select')?.value || '10';
    const openSections = new Set([...root.querySelectorAll('details[open]')].map(section => section.dataset.businessSection));
    const headings = ['Fiscal year end', 'Revenue', 'Free cash flow margin', 'Free cash flow per share', 'Diluted shares'];
    const rows = history?.rows || [];
    const fields = [['revenue', compact], ['margin', percent], ['per_share', decimal], ['shares', compact]];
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
    if (notes?.moat?.evidence) {
      const evidence = disclosure(moat, 'moat', 'Read moat evidence');
      element('p', notes.moat.evidence, evidence);
      element('small', 'Your M.C.F.F. moat research', evidence);
    } else {
      element('p', 'No confirmed moat evidence is saved. Review switching costs, product advantages and customer retention in M.C.F.F.', moat);
      showObservations('moat', moat);
    }

    const progress = element('article', null, questions);
    element('h3', 'Is the business getting better?', progress);
    const fiscalRows = rows.filter(r => !r.ttm);
    const latest = fiscalRows[0];
    if (latest?.change) {
      const summary = element('ul', null, progress);
      ['Revenue', 'Cash flow margin', 'Cash flow per share'].forEach((label, index) => {
        const [key] = fields[index];
        const value = latest.change[key];
        const movement = value == null ? 'comparison unavailable' : value > 0 ? 'improved' : value < 0 ? 'declined' : 'flat';
        const prior = fiscalRows[1][key];
        let detail = '';
        if (value != null) {
          if (key === 'margin') detail = ' · ' + (value * 100).toFixed(1) + ' pp';
          else if (prior > 0) detail = ' · ' + format(value / prior, percent);
          else if (key === 'per_share') detail = ' · ' + format(prior, decimal) + ' → ' + format(latest[key], decimal);
        }
        element('li', label + ' ' + movement + detail, summary);
      });
      element('small', fiscalRows[1].date + ' → ' + latest.date, progress);
    } else {
      element('p', 'Two consecutive reported fiscal years are needed to compare progress.', progress);
    }

    const future = element('article', null, questions);
    element('h3', 'Can it stay strong for 10–20 years?', future);
    const risk = notes?.future?.risks || notes?.moat?.risks;
    if (notes?.future?.evidence || risk) {
      const outlook = disclosure(future, 'future', 'Read outlook and thesis risks');
      if (notes.future?.evidence) {
        element('p', notes.future.evidence, outlook);
        element('small', 'Your M.C.F.F. future research', outlook);
      }
      if (risk) {
        element('h4', 'What would change the thesis?', outlook);
        element('p', risk, outlook);
      }
    } else {
      element('p', 'No confirmed long-term thesis is saved. Review whether customers will still need the product and how the company can keep growing.', future);
      showObservations('future', future);
    }
    const link = element('a', 'Open M.C.F.F. evidence →', future);
    link.href = mcffLink;

    function showObservations(key, parent) {
      const observations = notes?.[key]?.observations || [];
      if (!observations.length) return;
      element('small', 'Signals from reported financials', parent);
      const list = element('ul', null, parent);
      observations.forEach(observation => element('li', observation, list));
    }

    function disclosure(parent, key, label) {
      const panel = element('details', null, parent);
      panel.dataset.businessSection = key;
      panel.open = openSections.has(key);
      element('summary', label, panel);
      return panel;
    }

    if (!rows.length) return;
    const historyPanel = disclosure(root, 'history', 'Fiscal-year track record · ' + rows.filter(r => !r.ttm).length + ' reported' + (rows[0].ttm ? ' + TTM' : ''));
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
      const ttm = rows[0].ttm ? rows[0] : null;
      const fiscal = rows.filter(r => !r.ttm);
      const latestYear = fiscal.length ? Number(fiscal[0].date.slice(0, 4)) : 0;
      const chosen = fiscal.filter(r => latestYear - Number(r.date.slice(0, 4)) < limit).slice(0, limit);
      const selected = ttm ? [ttm].concat(chosen) : chosen;
      let text = 'Showing ' + chosen.length + ' of the requested ' + limit + ' fiscal years';
      if (chosen.length < limit && history.earliest) {
        text += ' — the SEC\'s machine-readable filings for this company start with fiscal ' + history.earliest;
      }
      text += ' · ' + history.source + ' · ' + (history.currency || 'reporting currency') +
        '. Per-share figures use diluted shares, adjusted for stock splits.';
      if (ttm) text += ' ' + ttm.note;
      text += ' "—" means the filing for that year doesn\'t carry the figure in a form the app can read.';
      coverage.textContent = text;
      for (const row of selected) {
        const tr = body.insertRow();
        if (row.ttm) tr.className = 'business-ttm';
        element('th', row.label || row.date, tr).scope = 'row';
        for (const [key, formatter] of fields) {
          const value = format(row[key], formatter);
          const change = row.change?.[key];
          const cell = element('td', value, tr);
          if (Number.isFinite(change) && change !== 0) {
            const direction = element('small', change > 0 ? '↑ vs prior year' : '↓ vs prior year', cell);
            // More shares is worse for owners, so the colours flip for that column.
            direction.className = (key === 'shares' ? change < 0 : change > 0) ? 'business-up' : 'business-down';
          }
        }
      }
    }

    select.addEventListener('change', renderRows);
    renderRows();
  };
})();
