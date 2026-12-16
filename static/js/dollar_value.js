/* Display the institutional valuation snapshot, and preview custom discounts. */
(() => {
  const money = value => value == null ? '—' : new Intl.NumberFormat('en-US', {
    style: 'currency', currency: 'USD'
  }).format(value);
  const cents = value => value == null ? '—' : value.toLocaleString('en-US', {maximumFractionDigits: 1}) + '¢';
  const dollarRatio = value => (value >= 100 ? money(value / 100) : cents(value)) + ' on the dollar';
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

  function priceRelation(margin) {
    if (Math.abs(margin) < .0005) return 'At the modeled value';
    return percent(Math.abs(margin)).replace(/^\+/, '') + (margin > 0 ? ' discount' : ' premium');
  }

  function meter(value) {
    const bar = element('meter', null, 'dv-meter ' + (value > 100 ? 'is-premium' : ''));
    bar.max = 100;
    bar.value = Math.min(value, 100);
    bar.setAttribute('aria-label', dollarRatio(value) + ' compared with the estimated value');
    return bar;
  }

  function comparison(view) {
    const m = view.measures || {};
    if (m.cents_paid == null) return view.research_only ? 'Research only' : 'Comparison unavailable';
    return dollarRatio(m.cents_paid) + ' of estimated business value';
  }

  function render(node, view) {
    if (!node || !view) return;
    const m = view.measures || {};
    const priorDiscount = node.querySelector('input')?.value;
    const priorOpen = node.querySelector('.dv-ladder')?.open;
    const heading = element('h3', 'Dollar Value');
    const meta = [view.research_only ? 'Research only' : 'Institutional valuation',
      ({medium: 'Moderate', high: 'High', low: 'Low'}[view.confidence] || 'Insufficient') + ' confidence',
      view.quality ? 'M.C.F.F. ' + view.quality.toLowerCase() : null].filter(Boolean).join(' · ');
    node.replaceChildren(heading, element('p', meta, 'dv-meta'));
    if (view.estimate_source) {
      node.append(element('p', 'Estimated from ' + view.estimate_source +
        ' — the cash-flow model is missing filed inputs for this company. Research only.', 'dv-meta dv-source'));
    }
    const grid = element('dl', null, 'dv-grid');
    function tile(label, value, reason) {
      const cell = element('div');
      cell.append(element('dt', label), element('dd', value ?? reason, value == null ? 'dv-unavailable' : ''));
      grid.append(cell);
    }
    tile(view.quote_current ? 'Market price' : 'Last known price',
      view.price == null ? null : money(view.price), 'Quote unavailable');
    if (view.adr_scenario > 0) {
      tile('Blended P/E scenario · USD per ADR', money(view.adr_scenario));
      if (view.price > 0) {
        const paid = view.price / view.adr_scenario;
        tile('Price per $1 of scenario value', dollarRatio(100 * paid));
      }
      const stamp = [view.quote_source, view.quote_as_of].filter(Boolean).join(' · ');
      if (stamp) grid.append(element('small', stamp, 'dv-meta'));
      node.append(grid, element('p', 'TSMC · Four quarters of reported USD earnings per ADR through ' +
        view.financials_as_of + ' at a blended 20× earnings. Research only. Entry prices withheld.', 'dv-meta'));
      const link = element('a', 'Review earnings and the three scenarios →');
      link.href = '/thesis?ticker=TSM#model';
      node.append(link);
      return;
    }
    tile(view.research_only ? 'Base case · research estimate per share' : 'Base intrinsic value per share',
      view.value == null ? null : money(view.value), 'Valuation unavailable');
    if (m.cents_paid != null) {
      // With Low or Insufficient confidence a discount is not shown in green:
      // the numbers stay visible for research, in neutral colours.
      const neutral = !['medium', 'high'].includes(view.confidence);
      const hero = element('div', null, 'dv-price-read ' + (neutral ? 'is-research' : (m.margin_of_safety < 0 ? 'is-premium' : '')));
      const bar = meter(m.cents_paid);
      if (neutral) bar.classList.add('is-research');
      hero.append(element('small', neutral ? 'Market price relative to a research estimate (low confidence)' : 'Market price relative to estimated value'),
        element('strong', dollarRatio(m.cents_paid)),
        element('p', priceRelation(m.margin_of_safety)), bar);
      node.append(hero);
      tile('Estimated value per $1 invested', money(m.value_received));
      tile('Implied move to estimated value', percent(m.upside));
    } else {
      const withheld = element('div', null, 'dv-withheld');
      withheld.append(element('dt', 'Price comparisons withheld'),
        element('dd', view.pending ? 'Checking the latest earnings releases…' :
          view.comparison_reason || 'A supported valuation and current quote are required.'));
      grid.append(withheld);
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
        item.append(element('b', row.name + ' case · ' + (row.value == null ? 'unavailable' : money(row.value))),
          element('small', row.cents_paid == null ? 'Price comparison unavailable' :
            dollarRatio(row.cents_paid) + ' · ' + priceRelation(row.margin_of_safety)));
        band.append(item);
      }
      node.append(band);
    }
    if (view.can_alert !== true) {
      const notice = element('section', null, 'dv-entry-status');
      notice.append(element('h4', 'Buy price withheld'));
      const reasons = (view.entry_reasons || []).filter(reason => reason !== view.comparison_reason);
      if (reasons.length) {
        const list = element('ul');
        for (const reason of reasons) list.append(element('li', reason));
        notice.append(list);
      } else if (!view.comparison_reason) {
        notice.append(element('p', 'Entry requires a supported valuation and four passing M.C.F.F. gates.'));
      }
      node.append(notice);
    }
    if (view.ladder?.length) {
      ladder(node, view, priorDiscount, priorOpen);
    } else {
      if (!node.dataset.modelEditor && node.dataset.workbench) {
        const link = element('a', 'Open the institutional valuation');
        link.href = node.dataset.workbench + '#dollar-value';
        node.append(link);
      }
    }
  }

  function ladder(node, view, priorDiscount, priorOpen) {
    const details = element('details', null, 'dv-ladder');
    details.open = priorOpen ?? true;
    details.append(element('summary', view.can_alert ? 'Discount price ladder' : 'Scenario price ladder'));
    const steps = element('ul', null, 'dv-steps');
    const status = element('p', '', 'dv-meta');
    status.setAttribute('role', 'status');
    const label = element('label', 'Desired discount (%)');
    const input = element('input');
    Object.assign(input, {type: 'number', min: '0', max: '99.99', step: '0.01',
      value: priorDiscount ?? '20', inputMode: 'decimal'});
    label.append(input);
    const slider = element('input', null, 'dv-slider');
    Object.assign(slider, {type: 'range', min: '0', max: '99.99', step: '0.01', value: input.value});
    slider.setAttribute('aria-label', 'Adjust desired discount');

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
        dollarRatio((10000 - row.discount_bps) / 100), 'dv-level');
      level.type = 'button';
      level.addEventListener('click', () => {
        input.value = row.discount_bps / 100;
        preview();
      });
      const terms = element('div');
      terms.append(level, element('small', row.discount_bps ? row.discount_bps / 100 + '% discount' : 'Full modeled value'));
      item.append(terms, element('b', row.price == null ? 'Below one cent' : money(row.price)));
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
    const resultLabel = element('small', view.can_alert ? 'Maximum entry at this discount' : 'Scenario price at this discount');
    const resultAmount = element('strong');
    const resultDetails = element('span');
    result.append(resultLabel, resultAmount, resultDetails);
    result.setAttribute('aria-live', 'polite');
    const custom = element('button', 'Alert at this discount');
    custom.type = 'button';
    calculator.append(label, slider, result);
    if (view.can_alert) calculator.append(custom);
    const link = element('a', node.dataset.modelEditor ? 'Edit model assumptions' : 'Open calculator and assumptions');
    link.href = node.dataset.modelEditor || node.dataset.workbench + '#dollar-value';
    details.append(element('h4', 'Dollar Value Calculator'), calculator, steps, link, status);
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
      if (valid) slider.value = input.value;
      resultAmount.textContent = price == null ? 'Price unavailable' : money(price) + ' per share';
      resultDetails.textContent = price == null ? 'Choose a discount that leaves at least one cent per share.' :
        dollarRatio((10000 - bps) / 100) + (view.price >= .01
          ? ' · ' + (view.price <= price ? 'Market is at or below this level' :
            percent(1 - price / view.price).replace(/^\+/, '') + ' decline to reach this level') : '');
      custom.disabled = price == null;
      custom.onclick = () => setAlert(custom, bps, price);
    }
    input.addEventListener('input', preview);
    slider.addEventListener('input', () => {
      input.value = slider.value;
      preview();
    });
    preview();
  }

  function watchList(rows) {
    const wrap = element('div', null, 'dv-watch');
    wrap.append(element('h4', 'Every watchlist stock · price per $1 of estimated value'));
    const list = element('ol', null, 'dv-ranking');
    for (const row of rows) {
      const neutralRow = !['medium', 'high'].includes(row.confidence);
      const item = element('li', null, neutralRow ? 'is-research' : (row.margin_of_safety < 0 ? 'is-premium' : ''));
      const link = element('a', row.ticker);
      link.href = '/thesis?ticker=' + encodeURIComponent(row.ticker) + '#dollar-value';
      const top = element('div', null, 'dv-rank-line');
      top.append(link, element('b', dollarRatio(row.cents_paid)));
      const foot = element('div', null, 'dv-rank-line');
      foot.append(element('small', 'Price ' + money(row.price) + ' · Value ' + money(row.value)),
        element('small', priceRelation(row.margin_of_safety)));
      const tag = row.qualified ? 'Qualified · ' + ({medium: 'Moderate', high: 'High', low: 'Low'}[row.confidence] || 'Insufficient') + ' confidence'
        : 'Research estimate · ' + ({medium: 'Moderate', high: 'High', low: 'Low'}[row.confidence] || 'Insufficient') + ' confidence' +
          (row.estimate_source ? ' · from ' + row.estimate_source : '');
      const rowBar = meter(row.cents_paid);
      if (neutralRow) rowBar.classList.add('is-research');
      item.append(top, rowBar, foot, element('small', tag, 'dv-tag'));
      list.append(item);
    }
    wrap.append(rows.length ? list : element('p', 'No watchlist stock has a value estimate yet. Open each on Research once to build one.'));
    return wrap;
  }

  function ranking(node, rows, watch) {
    const list = element('ol', null, 'dv-ranking');
    for (const row of rows) {
      const item = element('li');
      const link = element('a', row.ticker);
      link.href = '/wealth/valuation?ticker=' + encodeURIComponent(row.ticker) + '#dollar-value';
      const top = element('div', null, 'dv-rank-line');
      top.append(link, element('b', dollarRatio(row.cents_paid)));
      const foot = element('div', null, 'dv-rank-line');
      foot.append(element('small', 'Market ' + money(row.price) + ' · Base value ' + money(row.value)),
        element('small', priceRelation(row.margin_of_safety)));
      item.append(top, meter(row.cents_paid), foot,
        element('small', row.score.toFixed(1) + '/40 M.C.F.F. · ' + row.weight.toFixed(1) + '% weight'));
      list.append(item);
    }
    node.replaceChildren(element('h4', 'Qualified to buy · M.C.F.F. and valuation'),
      rows.length ? list : element('p', 'No companies currently meet the valuation, M.C.F.F. and position criteria.'));
    if (watch) node.append(watchList(watch));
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
        ranking(node, result.ranking, result.watch);
      } catch (error) {
        delete disclosure.dataset.loaded;
        node.textContent = error.message;
      }
    });
  }
})();
