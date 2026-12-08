/* Display the institutional valuation snapshot, and preview custom discounts. */
(() => {
  const money = value => value == null ? '—' : new Intl.NumberFormat('en-US', {
    style: 'currency', currency: 'USD'
  }).format(value);
  const cents = value => value == null ? '—' : value.toLocaleString('en-US', {maximumFractionDigits: 1}) + '¢';
  const percent = value => value == null ? '—' : (100 * value).toLocaleString('en-US', {
    maximumFractionDigits: 1, signDisplay: 'exceptZero'
  }) + '%';

  function element(tag, content, className) {
    const node = document.createElement(tag);
    if (content != null) node.textContent = content;
    if (className) node.className = className;
    return node;
  }

  async function read(url, body) {
    const options = body ? {method: 'POST', headers: {
      'Content-Type': 'application/json',
      'X-CSRFToken': document.querySelector('meta[name="csrf-token"]')?.content || ''
    }, body: JSON.stringify(body)} : {};
    const response = await fetch(url, options);
    const data = await response.json();
    if (!response.ok || !data.ok) throw new Error(data.error || 'Valuation is temporarily unavailable.');
    return data;
  }

  function comparison(view) {
    const m = view.measures || {};
    if (m.cents_paid == null) return view.research_only ? 'Research only' : 'Comparison unavailable';
    return cents(m.cents_paid) + ' paid per $1 of estimated business value';
  }

  function render(node, view) {
    if (!node || !view) return;
    const m = view.measures || {};
    const priorDiscount = node.querySelector('input')?.value;
    const priorOpen = node.querySelector('details')?.open;
    const heading = element('h3', 'Dollar Value');
    const meta = [view.research_only ? 'Research only' : 'Institutional valuation',
      (view.confidence === 'medium' ? 'Moderate' : (view.confidence || 'Insufficient')) + ' confidence',
      view.quality ? 'M.C.F.F. ' + view.quality.toLowerCase() : null].filter(Boolean).join(' · ');
    node.replaceChildren(heading, element('p', meta, 'dv-meta'));
    const grid = element('dl', null, 'dv-grid');
    const fields = [
      [view.quote_current ? 'Market price' : 'Last known price', money(view.price)],
      [view.research_only ? 'Base research estimate' : 'Base intrinsic value', money(view.value)],
      ['Paid per $1 of value', cents(m.cents_paid)],
      ['Value received per $1 invested', money(m.value_received)],
      ['Margin of safety', percent(m.margin_of_safety)],
      ['Implied upside / downside', percent(m.upside)]
    ];
    for (const [label, value] of fields) {
      const tile = element('div');
      tile.append(element('dt', label), element('dd', value));
      grid.append(tile);
    }
    node.append(grid);
    if (view.quote_as_of || view.financials_as_of) {
      node.append(element('p', [
        view.quote_as_of && 'Quote ' + view.quote_as_of,
        view.financials_as_of && 'Financials through ' + view.financials_as_of
      ].filter(Boolean).join(' · '), 'dv-meta'));
    }
    if (view.scenarios?.some(row => row.value != null)) {
      const band = element('div', null, 'dv-scenarios');
      for (const row of view.scenarios) {
        const item = element('div');
        item.append(element('b', row.name + ' ' + money(row.value)),
          element('small', row.cents_paid == null ? 'Price comparison unavailable' :
            cents(row.cents_paid) + ' on the dollar · ' + percent(row.margin_of_safety) + ' margin of safety'));
        band.append(item);
      }
      node.append(band);
    }
    if (view.ladder?.length) {
      ladder(node, view, priorDiscount, priorOpen);
    } else {
      node.append(element('p', 'Entry levels and new alerts require current, supported valuation evidence and four passing M.C.F.F. gates.', 'dv-meta'));
      if (!node.dataset.modelEditor && node.dataset.workbench) {
        const link = element('a', 'Open the institutional valuation');
        link.href = node.dataset.workbench + '#dollar-value';
        node.append(link);
      }
    }
  }

  function ladder(node, view, priorDiscount, priorOpen) {
    const details = element('details');
    details.open = priorOpen ?? true;
    details.append(element('summary', 'Discount price ladder'));
    const steps = element('ul', null, 'dv-steps');
    const status = element('p', '', 'dv-meta');
    status.setAttribute('role', 'status');
    const label = element('label', 'Desired discount (%)');
    const input = element('input');
    Object.assign(input, {type: 'number', min: '0', max: '99.99', step: '0.01',
      value: priorDiscount ?? '20', inputMode: 'decimal'});
    label.append(input);

    async function setAlert(button, bps, price) {
      button.disabled = true;
      try {
        await read(node.dataset.dollarUrl, {discount_bps: bps, expected_price: price});
        button.textContent = 'Alert set';
        status.textContent = 'Saved in Watchlists. This alert follows the selected discount as intrinsic value changes.';
      } catch (error) {
        button.disabled = false;
        status.textContent = error.message;
      }
    }

    for (const row of view.ladder) {
      const item = element('li');
      const level = element('button', row.discount_bps === 0 ? '$1.00 on the dollar' :
        cents((10000 - row.discount_bps) / 100) + ' on the dollar', 'dv-level');
      level.type = 'button';
      level.addEventListener('click', () => {
        input.value = row.discount_bps / 100;
        preview();
      });
      item.append(level, element('b', money(row.price)));
      if (view.can_alert && row.price != null) {
        const button = element('button', 'Alert');
        button.type = 'button';
        button.setAttribute('aria-label', 'Set alert at ' + level.textContent);
        button.addEventListener('click', () => setAlert(button, row.discount_bps, row.price));
        item.append(button);
      }
      steps.append(item);
    }
    const calculator = element('div', null, 'dv-calculator');
    const result = element('output');
    result.setAttribute('aria-live', 'polite');
    const custom = element('button', 'Alert at this discount');
    custom.type = 'button';
    calculator.append(label, result);
    if (view.can_alert) calculator.append(custom);
    const link = element('a', node.dataset.modelEditor ? 'Edit model assumptions' : 'Open calculator and assumptions');
    link.href = node.dataset.modelEditor || node.dataset.workbench + '#dollar-value';
    details.append(steps, element('h4', 'Dollar Value Calculator'), calculator, link, status);
    node.append(details);

    // Use the decimal digits supplied by the authoritative model so a target
    // exactly on a cent stays on that cent after multiplying by the discount.
    function preview() {
      const bps = Math.round(Number(input.value) * 100);
      const valid = input.value !== '' && input.validity.valid;
      const [coefficient, exponent = '0'] = String(view.value).toLowerCase().split('e');
      const [whole, fraction = ''] = coefficient.split('.');
      const shift = Number(exponent) - fraction.length - 2;
      const units = BigInt(whole + fraction) * BigInt(valid ? 10000 - bps : 0);
      const pennies = shift < 0 ? units / 10n ** BigInt(-shift) : units * 10n ** BigInt(shift);
      const price = valid && pennies ? Number(pennies) / 100 : null;
      result.textContent = price == null ? 'Enter a discount with a positive cent price.' :
        money(price) + ' per share · ' + cents((10000 - bps) / 100) + ' on the dollar';
      custom.disabled = price == null;
      custom.onclick = () => setAlert(custom, bps, price);
    }
    input.addEventListener('input', preview);
    preview();
  }

  function ranking(node, rows) {
    const list = element('ol', null, 'dv-ranking');
    for (const row of rows) {
      const item = element('li');
      const link = element('a', row.ticker);
      link.href = '/wealth/valuation?ticker=' + encodeURIComponent(row.ticker) + '#dollar-value';
      item.append(link, element('b', cents(row.cents_paid) + ' on the dollar'),
        element('small', row.score.toFixed(1) + '/40 M.C.F.F. · ' + row.weight.toFixed(1) + '% weight'));
      list.append(item);
    }
    node.replaceChildren(rows.length ? list : element('p', 'No companies currently meet the valuation, M.C.F.F. and position criteria.'));
  }

  window.DollarValue = {render, read, cents, comparison, ranking};
  for (const slot of document.querySelectorAll('[data-dollar-autoload]')) {
    read(slot.dataset.dollarUrl).then(view => render(slot, view)).catch(() => {
      slot.textContent = 'Dollar Value is temporarily unavailable.';
    });
  }
  for (const disclosure of document.querySelectorAll('[data-dollar-ranking-url]')) {
    disclosure.addEventListener('toggle', async () => {
      if (!disclosure.open || disclosure.dataset.loaded) return;
      const node = disclosure.querySelector('[data-ranking-results]');
      disclosure.dataset.loaded = '1';
      try {
        const result = await read(disclosure.dataset.dollarRankingUrl);
        ranking(node, result.ranking);
      } catch (error) {
        delete disclosure.dataset.loaded;
        node.textContent = error.message;
      }
    });
  }
})();
