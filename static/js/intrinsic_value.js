(() => {
  const root = document.getElementById('intrinsic-value');
  if (!root) return;
  const get = name => root.querySelector('[data-iv="' + name + '"]');
  const action = name => root.querySelector('[data-iv-action="' + name + '"]');
  const usd = new Intl.NumberFormat('en-US', {style: 'currency', currency: 'USD'});
  const compact = new Intl.NumberFormat('en-US', {notation: 'compact', maximumFractionDigits: 2});
  const available = value => value != null && Number.isFinite(value);
  const money = value => available(value) ? usd.format(value) : '—';
  const percent = value => available(value) ? (100 * value).toFixed(1) + '%' : '—';
  const amount = value => available(value) ? compact.format(value) : '—';
  const signed = value => available(value) ? (value > 0 ? '+' : '') + money(value) : '—';
  const cases = ['bear', 'base', 'bull'];
  const zoneFields = {aggressive: 'Aggressive accumulation discount', strong: 'Strong buy discount', gradual: 'Gradual accumulation discount', premium: 'Fair value premium', significant: 'Significantly overvalued premium'};
  const scenarioFields = {growth: 'Starting growth', margin: 'Terminal FCFF margin', discount: 'Discount rate', terminal: 'Terminal growth', reinvestment_rate: 'Investment per $1 of added revenue', terminal_roic: 'Terminal return on invested capital', operating_tax_rate: 'Operating tax rate'};
  const labels = {initial_margin: 'Starting FCFF margin', cfo: 'Operating cash flow', fcf: 'Free cash flow',
    fcf_margin: 'FCF margin', operating_margin: 'Operating margin', gross_margin: 'Gross margin', eps: 'GAAP diluted EPS'};
  const labelOf = key => labels[key] || key.replaceAll('_', ' ').replace(/^./, c => c.toUpperCase());
  const elem = (tag, value) => {
    const node = document.createElement(tag);
    if (value != null) node.textContent = value;
    return node;
  };
  const write = (name, text) => { get(name).textContent = text; };
  function definition(node, name, value) {
    node.append(elem('dt', name), elem('dd', value));
  }

  function table(node, headings, rows, highlight = false) {
    node.replaceChildren();
    if (!rows.length) {
      node.append(elem('p', 'Comparable figures are unavailable.'));
      return;
    }
    const grid = elem('table');
    const head = grid.createTHead().insertRow();
    headings.forEach(heading => {
      const th = elem('th', heading);
      th.scope = 'col';
      head.append(th);
    });
    const body = grid.createTBody();
    rows.forEach((values, i) => {
      const row = body.insertRow();
      values.forEach((value, j) => {
        const cell = row.insertCell();
        cell.textContent = value;
        if (highlight && i === 2 && j === 3) cell.dataset.mid = '';
      });
    });
    node.append(grid);
  }

  async function request(url, payload, signal) {
    const options = {cache: 'no-store', signal};
    if (payload) {
      options.method = 'POST';
      options.headers = {'Content-Type': 'application/json'};
      options.body = JSON.stringify(payload);
    }
    const response = await fetch(url, options);
    const json = await response.json().catch(() => ({}));
    if (!response.ok || !json.ok) throw new Error(json.error || 'Valuation is temporarily unavailable.');
    return json;
  }

  let state;
  let timer;
  let pending;
  function renderCashFlowBridge(data, base) {
    const bridge = get('bridge');
    const ready = data.method === 'fcff' && available(base.value);
    get('bridge-card').hidden = !ready;
    bridge.replaceChildren();
    if (!ready) return;
    const steps = [
      ['Reported inputs', [['Trailing revenue', amount(data.revenue)], ['Operating cash flow', amount(data.cfo)],
        ['Less capital spending', amount(data.capex)], ['Reported free cash flow', amount(data.fcf)],
        ['Add after-tax financing interest', amount(data.after_tax_interest)], ['Less stock-based compensation', amount(data.sbc)],
        ['Less after-tax investment interest', amount(data.after_tax_investment_interest)], ['Starting owner cash flow', amount(data.fcff)]]],
      ['Present value', [['Cash flows in years 1–' + base.assumptions.years, amount(base.forecast_pv)],
        ['Cash flows after year ' + base.assumptions.years, amount(base.terminal_pv)],
        ['Share of enterprise value beyond forecast', percent(base.terminal_share)], ['Enterprise value', amount(base.enterprise_value)]]],
      ['Value per share', [['Add cash', amount(data.cash)], ['Add short-term investments', amount(data.bridge_investments)],
        ['Less debt', amount(data.debt)], ['Less finance leases', amount(data.finance_lease_debt)],
        ['Less reported minority claims', amount(data.minority_claims)],
        ['Equity value', amount(base.equity_value)], ['Share denominator used', amount(data.shares)],
        ['Base estimate per share', money(base.value)]]],
    ];
    steps.forEach(([title, values]) => {
      const section = elem('section');
      const list = elem('dl');
      list.className = 'iv-list';
      values.forEach(([k, v]) => definition(list, k, v));
      section.append(elem('h3', title), list);
      bridge.append(section);
    });
    const foot = elem('p', percent(base.assumptions.discount) + ' discount rate · ' +
      percent(base.assumptions.terminal) + ' terminal growth · Financials through ' + (data.period_end || '—') +
      ' · Filed ' + (data.filed || '—') +
      ' · Shares ' + (data.share_source || 'source unavailable') + (data.share_as_of ? ' · ' + data.share_as_of : ''));
    addFilingLink(foot, data.filing_url, 'SEC filing ↗');
    bridge.append(foot);
    if (base.assumptions.terminal_roic != null) {
      bridge.append(elem('p', 'FCFF = operating income after tax − reinvestment. GAAP operating income includes expensed stock compensation. ' +
        'Early years blend filed cash-flow investment intensity where available. The forecast transitions from investment per dollar of new sales to terminal reinvestment equal to after-tax operating income × terminal growth ÷ terminal return on capital. ' +
        'Enterprise value = discounted forecast FCFF + discounted terminal FCFF ÷ (discount rate − terminal growth). ' +
        'Equity value per share uses the larger of the current and comparable diluted share count.'));
    }
  }

  function addFilingLink(parent, url, label) {
    if (!url?.startsWith('https://www.sec.gov/Archives/')) return;
    const link = elem('a', label);
    link.href = url;
    parent.append(' · ', link);
  }

  function renderCycle(data) {
    const host = get('cycle');
    host.replaceChildren();
    if (data.method !== 'fcff') return;
    const years = data.cycle?.years;
    if (data.operating_margin != null) {
      host.append(elem('p', 'Starting revenue growth decelerates toward terminal growth over the forecast. Operating margins transition from filed trailing results to the scenario’s long-run margin. Reinvestment funds growth, including net capital spending and working capital.'));
    } else {
      host.append(elem('p', years?.length
      ? 'Bear, base and bull start from the lower quartile, median and upper quartile of annual revenue growth and free cash flow margins. The model adjusts cash margins for after-tax interest.'
      : 'The aggregate forecast uses the available fiscal growth and margin inputs. Cycle assumptions require four consecutive SEC fiscal years.'));
    }
    if (years?.length) host.append(elem('small', 'SEC fiscal years ' + years.at(-1).date + ' through ' + years[0].date));
    const mix = data.sales_mix;
    if (!mix) return;
    const line = elem('small', 'Fiscal ' + mix.period_end + ' sales mix · Products ' + amount(mix.reported.product) +
      ' · Services ' + amount(mix.reported.services) +
      '. The forecast applies that mix to trailing revenue and fades the historical growth gap between the two lines.');
    addFilingLink(line, mix.source, '10-K ↗');
    host.append(line);
  }

  function renderModel(model) {
    const dollarSlot = root.querySelector('#dollar-value');
    window.DollarValue?.render(dollarSlot, model.dollar_value);
    dollarSlot?.querySelector('[href="#valuation-assumptions"]')?.addEventListener('click', () => {
      const disclosure = document.getElementById('valuation-assumptions');
      if (disclosure) disclosure.open = true;
    });
    const d = model.inputs;
    const base = model.scenarios.base;
    const comparison = base.market_comparison;
    const confidence = model.confidence || {};
    const researchOnly = !['medium', 'high'].includes(confidence.level);
    write('method', d.method_label);
    write('value-label', researchOnly ? 'Research estimate per share' : 'Base estimate per share');
    write('value', money(base.value));
    write('quote', model.quote.price == null ? 'Quote unavailable' :
      (model.quote.current ? 'Market ' : 'Last known ') + money(model.quote.price) + ' · ' + (model.quote.as_of || 'timestamp unavailable'));
    write('range', [money(model.scenarios.bear.value), money(model.scenarios.bull.value)].join(' / '));
    write('model-date', d.period_end ? 'Financials through ' + d.period_end : 'Fiscal period unavailable');
    const sensitivity = model.discount_zone_changes || [];
    const zoneNote = get('zone-note');
    const nearFair = ['Fair value', 'Fairly valued'].includes(comparison.class) || sensitivity.some(row => ['Fair value', 'Fairly valued'].includes(row.zone));
    zoneNote.replaceChildren();
    zoneNote.hidden = researchOnly || !sensitivity.length;
    if (!zoneNote.hidden) {
      zoneNote.append(elem('b', nearFair ? 'Near fair value under some assumptions.' : 'The price zone is sensitive to the discount rate.'));
      zoneNote.append(' Holding other inputs fixed, ' + sensitivity.map(row =>
        percent(row.discount) + ' gives ' + money(row.value) + ' (' + row.zone.toLowerCase() + ')').join(' and ') + '.');
    }
    root.dispatchEvent(new CustomEvent('primary-valuation', {bubbles: true, detail: {
      label: d.method_label, value: base.value, assumptions: base.assumptions,
      cashFlowCheck: state.cash_flow_cross_check, method: model.method, researchOnly,
      basis: {fcff: 'Enterprise cash flow, adjusted for cash and debt',
        ddm: 'Common dividends', residual_income: 'Book equity and residual earnings'}[model.method] || 'Model inputs unavailable'
    }}));
    renderCashFlowBridge(d, base);
    renderCycle(d);
    write('zone', researchOnly ? 'Research only' : (comparison.class || 'Comparison pending'));
    const measures = [];
    if (researchOnly && confidence.reasons?.length) measures.push(confidence.reasons[0]);
    if (!researchOnly && comparison.margin_of_safety != null) measures.push(percent(comparison.margin_of_safety) + ' margin of safety');
    if (!researchOnly && comparison.upside != null) measures.push(percent(comparison.upside) + ' implied move');
    if (state.earnings.financials_pending) measures.push('Latest release pending financial inputs');
    write('safety', measures.join(' · ') || 'Comparison unavailable');
    const gauge = get('gauge');
    gauge.replaceChildren();
    if (!researchOnly && comparison.class && base.value > 0) {
      const meter = elem('meter');
      meter.min = 0;
      meter.max = Math.max(2, model.quote.price / base.value);
      meter.value = model.quote.price / base.value;
      meter.optimum = 0.65;
      meter.low = 1 - model.zones.accumulate;
      meter.high = 1 + model.zones.fair;
      meter.setAttribute('aria-label', 'Market price as a multiple of base intrinsic value');
      gauge.append(meter, elem('small', 'Price is ' + meter.value.toFixed(2) + '× base intrinsic value'));
    }
    const grid = get('scenarios');
    grid.replaceChildren();
    cases.forEach(name => {
      const s = model.scenarios[name];
      const card = elem('article');
      card.append(elem('small', labelOf(name)), elem('strong', money(s.value)),
        elem('small', s.assumptions.years + ' years · ' + percent(s.assumptions.discount) + ' discount'));
      if (s.reason) card.append(elem('small', s.reason));
      if (!researchOnly && s.market_comparison.upside != null) {
        card.append(elem('small', percent(s.market_comparison.upside) + ' implied move'));
      }
      if (available(s.revenue_cagr)) {
        card.append(elem('small', 'Revenue growth · ' + percent(s.forecast[0].growth) + ' in year 1 · ' +
          percent(s.revenue_cagr) + ' annualized over ' + s.assumptions.years + ' years'));
      }
      grid.append(card);
    });
    table(get('relative'), ['Comparison only', 'Multiple', 'Formula and source'],
      (state.relative_checks || []).map(row => [row.label, row.multiple == null ? 'Withheld' : Number(row.multiple).toFixed(1) + '×',
        row.formula + ' · ' + row.source + (row.as_of ? ' · ' + row.as_of : '') + (row.multiple == null ? ' · ' + row.reason : '')]));
    write('reverse', percent(model.reverse_growth));
    const growthBasis = model.method === 'ddm' ? 'distribution' : 'revenue';
    write('reverse-note', model.reverse_growth == null
      ? (model.reverse_bound
        ? 'The quote exceeds ' + money(model.reverse_bound.modeled_value) + ', the value at the ' +
          percent(model.reverse_bound.starting_growth) + ' starting growth limit under these assumptions.'
        : 'No unique implied growth estimate within the modeled bounds and available evidence.')
      : 'Starting ' + growthBasis + ' growth implied by the market price, holding the other assumptions constant.' +
        (available(model.reverse_revenue_cagr) ? ' That averages ' + percent(model.reverse_revenue_cagr) +
          ' annually over ' + base.assumptions.years + ' years.' : '') +
        ' Uses the active base case’s ' + percent(base.assumptions.discount) + ' discount rate.' +
        (model.reverse_check ? ' ' + model.reverse_check.verdict +
          (model.reverse_check.historical != null ? ' (median historical growth ' + percent(model.reverse_check.historical) + ').' : '.') : ''));
    const c = model.capital_cost;
    write('cost', (model.method === 'fcff' ? 'Model discount ' + percent(base.assumptions.discount) + ' · target debt weight ' + percent(c.target_debt_weight) + ' · quote-weighted WACC ' + percent(c.wacc) : 'Cost of equity ' + percent(c.cost_of_equity))
      + ' · Risk-free rate ' + percent(c.risk_free) + ' · ' + c.risk_free_source
      + (c.risk_free_as_of ? ' · observed ' + c.risk_free_as_of.slice(0, 10) : '')
      + ' · Equity risk premium assumption ' + percent(c.equity_risk_premium));
    table(get('sensitivity'), ['Discount / Terminal', ...model.sensitivity.terminal.map(percent)],
      model.sensitivity.rows.map(row => [percent(row.discount), ...row.values.map(money)]), true);
    const ranges = get('ranges');
    ranges.replaceChildren();
    if (model.dollar_value?.can_alert !== true || !comparison.ranges.length) {
      definition(ranges, 'Entry ranges', model.dollar_value?.entry_reasons?.[0] || 'No eligible entry ranges');
    } else {
      comparison.ranges.forEach(r => definition(ranges, r.label, r.to == null ? 'Above ' + money(r.from) : money(r.from) + ' – ' + money(r.to)));
    }
    write('sources', (d.sources.map(s => s.name).join(' · ') || 'Source unavailable') +
      ' · Report period ' + (d.period_end || '—') + ' · Filed ' + (d.filed || '—') +
      ' · Model saved ' + (model.model_as_of?.slice(0, 10) || '—') + ' · Quote ' + (model.quote.source || 'unavailable'));
    if (d.guidance) get('sources').append(elem('small', (d.cycle ? 'Next-quarter management guidance · ' :
      'The starting growth model blends historical growth with the next-quarter guidance midpoint when comparable. ') + d.guidance.text));
    const financials = get('financials');
    financials.replaceChildren();
    [['Trailing revenue', amount(d.revenue)], ['Revenue growth YoY', percent(d.revenue_growth)],
      ['Trailing net income', amount(d.earnings)], ['Estimated trailing diluted EPS', money(d.ttm_eps)],
      ['Operating cash flow', amount(d.cfo)], ['Capital expenditures', amount(d.capex)], ['Free cash flow', amount(d.fcf)],
      ['FCF YoY / margin', percent(d.fcf_growth) + ' / ' + percent(d.fcf_margin)], ['Cash / debt', amount(d.cash) + ' / ' + amount(d.debt)],
      ['Reported common shares', amount(d.reported_current_shares)], ['Reported diluted shares', amount(d.reported_diluted_shares)],
      ['Share denominator used', amount(d.shares)], ['Trailing operating income', amount(d.operating_income)],
      ['Trailing / normalized operating margin', percent(d.operating_margin) + ' / ' + percent(d.normalized_operating_margin)],
      ['Separate capitalized software spending', amount(d.software_capex)], ['Share-count source', (d.share_source || '—') +
        (d.share_as_of ? ' · as of ' + d.share_as_of : d.share_fetched_at ? ' · fetched ' + d.share_fetched_at.slice(0, 10) : '')], ['Annual dilution', percent(d.dilution)],
      ['Starting FCFF margin', percent(d.initial_margin)], ['Interest', amount(d.interest) + ' · ' + (d.interest_source || '—')],
      ['Tax rate', percent(d.tax_rate) + ' · ' + c.tax_source], ['Cost of debt', percent(c.cost_of_debt) + ' · ' + c.debt_rate_source],
      ['Beta', c.beta + ' · ' + c.beta_source], ['Enterprise value', amount(base.enterprise_value)], ['Equity value', amount(base.equity_value)],
      ['Terminal value contribution', percent(base.terminal_share)]].forEach(([k, v]) => definition(financials, k, v));
    if (d.debt_disclosure) {
      const evidence = elem('p', d.debt_disclosure.text + ' ');
      addFilingLink(evidence, d.debt_disclosure.url, 'Debt disclosure ↗');
      get('sources').append(evidence);
    }
    const periods = get('periods');
    periods.replaceChildren();
    for (const row of d.financial_periods || []) {
      const paragraph = elem('p', (row.period_end || 'Period unavailable') + ' · filed ' + (row.filed || '—') + ' ');
      addFilingLink(paragraph, row.url, 'SEC filing ↗');
      const facts = Object.entries(row.fact_sources || {}).map(([key, fact]) =>
        labelOf(key) + ' · ' + fact.tag + (fact.derived ? ' (derived from filed periods)' : ''));
      if (row.operating_income_basis) facts.unshift(row.operating_income_basis);
      if (facts.length) paragraph.append(elem('small', facts.join(' · ')));
      periods.append(paragraph);
    }
    table(get('annual'), ['Fiscal year', 'Revenue', 'Revenue growth', 'Operating cash flow', 'CapEx', 'FCF', 'FCF growth', 'Margin', 'Diluted shares'],
      d.historical.map(r => [r.period_end || '—', amount(r.revenue), percent(r.revenue_growth), amount(r.cfo), amount(r.capex),
        amount(r.fcf), percent(r.fcf_growth), percent(r.fcf_margin), amount(r.shares)]));
    const flowLabel = {fcff: 'Base FCFF', ddm: 'Base dividends', residual_income: 'Base residual income'}[model.method] || 'Base cash flow';
    const splitSales = available(base.forecast[0]?.product_revenue);
    const salesColumns = splitSales ? ['Base products', 'Base services'] : model.method === 'fcff' ? ['Base revenue'] : [];
    const operatingColumns = base.assumptions.terminal_roic == null ? [] : ['Operating margin', 'After-tax operating income', 'Reinvestment'];
    table(get('forecast'), ['Year', ...salesColumns, ...operatingColumns, 'Bear discounted', flowLabel, 'Base discounted', 'Bull discounted'],
      base.forecast.map((r, i) => [r.year, ...(splitSales ? [amount(r.product_revenue), amount(r.service_revenue)] :
        salesColumns.length ? [amount(r.revenue)] : []), ...(operatingColumns.length ? [percent(r.margin), amount(r.nopat), amount(r.reinvestment)] : []), amount(model.scenarios.bear.forecast[i]?.present_value), amount(r.cash_flow),
        amount(r.present_value), amount(model.scenarios.bull.forecast[i]?.present_value)]).concat(
        base.forecast.length ? [['Terminal PV', ...salesColumns.map(() => '—'), ...operatingColumns.map(() => '—'), amount(model.scenarios.bear.terminal_pv), '—',
          amount(base.terminal_pv), amount(model.scenarios.bull.terminal_pv)]] : []));
    write('notes', [...d.missing.map(item => 'Missing: ' + item + '.'), ...model.notes, ...(confidence.reasons || [])].join(' '));
  }

  function control(name, field, value, select = false) {
    const label = elem('label', name);
    const input = elem(select ? 'select' : 'input');
    input.name = field;
    if (select) {
      [5, 10, 20].forEach(years => {
        const option = elem('option', years + ' years');
        option.value = years;
        input.append(option);
      });
      input.value = value;
    } else {
      input.type = 'number';
      input.inputMode = 'decimal';
      input.step = '0.01';
      input.value = Number((100 * value).toFixed(3)).toString();
    }
    label.append(input);
    return label;
  }

  function controls(model) {
    const fieldsets = [get('cases'), get('bands')];
    fieldsets.forEach(fieldset => Array.from(fieldset.children).slice(1).forEach(node => node.remove()));
    cases.forEach(name => {
      const s = model.defaults[name];
      const row = elem('div');
      row.className = 'iv-controls-row';
      row.dataset.case = name;
      row.append(elem('b', labelOf(name)));
      Object.entries(scenarioFields).forEach(([key, label]) => {
        if (s[key] != null) row.append(control((key === 'margin' && s.terminal_roic != null ? 'Terminal operating margin' : label) + ' (%)', key, s[key]));
      });
      row.append(control('Horizon', 'years', s.years, true));
      fieldsets[0].append(row);
    });
    Object.entries(zoneFields).forEach(([key, label]) => fieldsets[1].append(control(label, key, model.zones[key])));
    get('controls').hidden = !state.revision;
  }

  function edit(saveZones = false) {
    if (pending) pending.abort();
    clearTimeout(timer);
    const dollarSlot = root.querySelector('#dollar-value');
    for (const button of dollarSlot?.querySelectorAll('button') || []) button.disabled = true;
    timer = setTimeout(async () => {
      const form = get('controls');
      const assumptions = Object.fromEntries(cases.map(name => [name, Object.fromEntries(
        Array.from(form.querySelector('[data-case="' + name + '"]').querySelectorAll('input,select'),
          el => [el.name, el.value === '' ? null : Number(el.value) / (el.name === 'years' ? 1 : 100)])
      )]));
      const zones = Object.fromEntries(Array.from(get('bands').querySelectorAll('input'),
        el => [el.name, el.value === '' ? null : Number(el.value) / 100]));
      pending = new AbortController();
      write('edit-status', 'Recalculating…');
      try {
        const result = await request(root.dataset.modelUrl, {revision: state.revision, assumptions, zones, save_zones: saveZones}, pending.signal);
        renderModel(result.model);
        if (saveZones) state.model.zones = result.model.zones;
        write('edit-status', saveZones ? 'Price-zone rules saved for this account.' : 'Custom assumptions applied to the current workbench.');
      } catch (error) {
        if (error.name !== 'AbortError') {
          dollarSlot?.replaceChildren(elem('p', 'Refresh or reset the model to restore Dollar Value.'));
          write('edit-status', error.message);
        }
      }
    }, 160);
  }

  const svgNS = 'http://www.w3.org/2000/svg';
  function svgElement(tag, attrs) {
    const node = document.createElementNS(svgNS, tag);
    Object.entries(attrs).forEach(([k, v]) => node.setAttribute(k, v));
    return node;
  }

  function drawChart() {
    const host = get('chart');
    host.replaceChildren();
    const chart = state.chart;
    const mos = get('chart-mode').value === 'mos';
    const series = mos ? {mos: chart.valuations.map(p => ({date: p.date, value: p.mos}))} : {
      price: chart.prices, ...Object.fromEntries(cases.map(name => [name,
        chart.valuations.map(p => ({date: p.date, value: p[name]}))]))
    };
    const rows = Object.values(series).flat().filter(p => available(p.value));
    if (!rows.length) {
      host.append(elem('p', 'History starts when a supported valuation is saved.'));
      return;
    }
    const times = rows.map(p => Date.parse(p.date));
    const values = rows.map(p => p.value);
    const left = Math.min(...times);
    const span = Math.max(86400000, Math.max(...times) - left);
    const low = Math.min(...values);
    const spread = Math.max(1e-6, Math.max(...values) - low);
    const x = day => 30 + (Date.parse(day) - left) / span * 660;
    const y = value => 200 - (value - low) / spread * 170;
    const svg = svgElement('svg', {viewBox: '0 0 720 225', class: 'iv-chart', role: 'img',
      'aria-label': mos ? 'Historical margins of safety and earnings dates' : 'Market price, bear, base and bull valuations with earnings dates'});
    [30, 72, 115, 157, 200].forEach(level => svg.append(svgElement('line', {x1: 30, y1: level, x2: 690, y2: level})));
    [[30, low + spread], [115, low + spread / 2], [200, low]].forEach(([iy, value]) => {
      const text = svgElement('text', {x: 34, y: iy - 3, fill: '#a6bacf', 'font-size': 11});
      text.textContent = mos ? percent(value) : money(value);
      svg.append(text);
    });
    [left, left + span].forEach((stamp, i) => {
      const text = svgElement('text', {x: i ? 690 : 30, y: 217, 'text-anchor': i ? 'end' : 'start', fill: '#a6bacf', 'font-size': 11});
      text.textContent = new Date(stamp).toISOString().slice(0, 10);
      svg.append(text);
    });
    chart.earnings.forEach(e => {
      const dx = x(e.date);
      if (dx < 30 || dx > 690) return;
      const marker = svgElement('line', {class: 'iv-marker', x1: dx, y1: 19, x2: dx, y2: 200});
      const title = svgElement('title', {});
      title.textContent = e.label + ' · ' + e.date;
      marker.append(title);
      svg.append(marker);
    });
    const selected = state.history[Number(get('history-select').value)];
    if (selected) {
      const dx = x(selected.created_at.slice(0, 10));
      if (dx >= 30 && dx <= 690) svg.append(svgElement('line', {x1: dx, y1: 16, x2: dx, y2: 200, style: 'stroke:#fff'}));
    }
    Object.entries(series).forEach(([name, points]) => {
      let gap = true;
      const path = points.map(point => {
        if (!available(point.value)) { gap = true; return ''; }
        const coords = (gap ? 'M' : 'L') + x(point.date).toFixed(2) + ' ' + y(point.value).toFixed(2);
        gap = false;
        return coords;
      }).join(' ');
      if (path) svg.append(svgElement('path', {'data-series': name, d: path}));
      if (name !== 'price') points.filter(p => available(p.value)).forEach(p =>
        svg.append(svgElement('circle', {cx: x(p.date), cy: y(p.value), r: 2.7, fill: '#69e7db'})));
    });
    host.append(svg, elem('small', (mos ? 'Margin of safety' : 'White · Stock price | Amber · Bear | Cyan · Base | Green · Bull')
      + ' | Violet dashed · Earnings release'));
    svg.addEventListener('click', event => {
      const bounds = svg.getBoundingClientRect();
      const clickX = 720 * (event.clientX - bounds.left) / bounds.width;
      const nearest = state.history.reduce((best, point, i) => {
        const distance = Math.abs(x(point.created_at.slice(0, 10)) - clickX);
        return distance < best.distance ? {i, distance} : best;
      }, {i: -1, distance: Infinity});
      if (nearest.i >= 0) {
        get('history-select').value = nearest.i;
        showHistorySelection();
      }
    });
  }

  function showHistorySelection() {
    const i = Number(get('history-select').value);
    const point = state.history[i];
    if (point) {
      const previous = state.history[i - 1];
      const settings = point.assumptions.base;
      const changed = previous ? Object.keys(settings).filter(k => previous.assumptions.base[k] !== settings[k]) : [];
      write('history-detail', point.created_at.slice(0, 10) + ' · Report period ' + (point.period_end || '—') + ' · '
        + cases.map(name => labelOf(name) + ' ' + money(point.values[name])).join(' · ')
        + ' · Margin of safety ' + percent(point.margin_of_safety) + ' · Growth ' + percent(settings.growth)
        + ' · Discount ' + percent(settings.discount) + ' · Terminal growth ' + percent(settings.terminal)
        + (settings.margin == null ? '' : ' · Target FCFF margin ' + percent(settings.margin))
        + ' · ' + settings.years + ' years'
        + (changed.length ? ' · Assumptions changed: ' + changed.map(labelOf).join(', ') : ''));
    } else {
      write('history-detail', '');
    }
    drawChart();
  }

  function showEarnings() {
    const d = state.earnings;
    const node = get('earnings');
    node.replaceChildren();
    const r = d.release || {};
    const cmp = r.compare || {};
    if (r.filed) node.append(elem('p', (r.fiscal_label || 'Verified release') + ' · ' + r.filed));
    if (cmp.eps_est != null) node.append(elem('p', 'EPS (' + (cmp.eps_basis || 'reported') + ') ' + money(cmp.eps_actual)
      + ' vs consensus ' + money(cmp.eps_est) + (cmp.eps_verdict ? ' · ' + cmp.eps_verdict : '')));
    if (cmp.rev_est != null) node.append(elem('p', 'Revenue ' + amount(r.revenue) + ' vs consensus ' + amount(cmp.rev_est)));
    if (d.financials_pending) node.append(elem('p', 'Rerating is pending comparable filed cash-flow and balance-sheet data.'));
    if (d.change) {
      const c = d.change;
      node.append(elem('p', 'Base ' + c.direction + ' from ' + money(c.previous) + ' to ' + money(c.current)
        + '. Updated financials ' + signed(c.input_effect) + ' per share; changed assumptions ' + signed(c.assumption_effect) + ' per share.'));
      const changes = [...c.inputs_changed, ...c.assumptions_changed];
      if (changes.length) node.append(elem('p', 'Changed inputs: ' + changes.map(x => labelOf(x.field)).join(', ') + '.'));
    } else if (!d.financials_pending) node.append(elem('p', 'A comparable pre-release valuation has not been recorded.'));
    if (state.thesis) node.append(elem('p', 'Thesis evidence: ' + state.thesis.status + '. ' + state.thesis.reasons.join(' ')));
    if ((r.guidance || []).length) {
      const list = elem('ul');
      r.guidance.forEach(g => list.append(elem('li', g.text)));
      node.append(list);
    }
    const rows = d.comparison.rows || [];
    if (rows.length) {
      const host = elem('div');
      host.className = 'iv-scroll';
      const chg = c => c ? c.value.toFixed(1) + (c.kind === 'pts' ? ' pp' : '%') : '—';
      table(host, ['Metric', 'Latest', 'Prior Q', 'Year ago', 'QoQ', 'YoY'], rows.map(r => {
        const fmt = r.key.endsWith('margin') ? percent : r.key === 'eps' ? money : amount;
        return [labelOf(r.key), fmt(r.current), fmt(r.previous), fmt(r.year_ago), chg(r.qoq), chg(r.yoy)];
      }));
      node.append(host);
    }
  }

  function analyst(data) {
    const node = get('analyst');
    node.replaceChildren(elem('p', data.headline));
    const list = elem('ul');
    ['material', 'improved', 'deteriorated', 'risks'].flatMap(k => data[k] || [])
      .forEach(text => list.append(elem('li', text)));
    if (list.children.length) node.append(list);
    node.append(elem('small', data.by === 'ai' ? 'AI analysis · ' + data.model : 'Rules-based analysis of reported data and the displayed model'));
  }

  let refreshTimer;
  let loadGeneration = 0;
  function waitForFinancials(generation, retries = 6) {
    if (!retries) return;
    refreshTimer = setTimeout(async () => {
      const coverage = await request(root.dataset.modelUrl + '?coverage=1').catch(() => ({}));
      if (generation !== loadGeneration) return;
      if (coverage.refreshed) load();
      else waitForFinancials(generation, retries - 1);
    }, 10000);
  }

  async function load() {
    const generation = ++loadGeneration;
    clearTimeout(refreshTimer);
    if (pending) pending.abort();
    clearTimeout(timer);
    const status = get('status');
    action('refresh').disabled = true;
    status.hidden = false;
    status.textContent = 'Loading reported financials and today’s valuation…';
    try {
      state = await request(root.dataset.modelUrl);
      const quality = get('quality');
      quality.textContent = 'M.C.F.F. · ' + state.mcff;
      const business = state.business || {};
      window.renderBusinessOverview?.(get('business'), business, quality.href);
      get('business-card').hidden = false;
      const company = document.querySelector('#valuation [data-f="company"]');
      if (company && state.model.inputs.company) company.textContent = state.model.inputs.company;
      renderModel(state.model);
      controls(state.model);
      const select = get('history-select');
      select.replaceChildren();
      state.history.forEach((p, i) => {
        const option = elem('option', p.created_at.slice(0, 10) + (p.release.pending ? ' · Release pending' : ' · ' + money(p.values.base)));
        option.value = i;
        select.append(option);
      });
      if (state.history.length) select.value = state.history.length - 1;
      get('history-select-label').hidden = !state.history.length;
      write('history-source', state.chart.price_source ? 'Historical closes · ' + state.chart.price_source : 'Historical closes unavailable');
      showHistorySelection();
      showEarnings();
      analyst(state.analyst);
      action('ai').hidden = !state.ai.enabled;
      if (state.ai.enabled) action('ai').textContent = 'Generate AI brief · ~' + money(state.ai.estimate);
      get('results').hidden = false;
      status.hidden = state.model.available && !state.refreshing_financials;
      if (!status.hidden) {
        status.textContent = state.refreshing_financials
          ? 'Refreshing the financial inputs. The valuation will update when the filing data arrives.'
          : (state.model.confidence?.reasons?.join(' · ') || 'The valuation estimate is unavailable.');
        if (state.refreshing_financials) waitForFinancials(generation);
      }
    } catch (error) {
      status.textContent = error.message;
    }
    action('refresh').hidden = false;
    action('refresh').disabled = false;
  }

  action('ai').addEventListener('click', async () => {
    action('ai').disabled = true;
    write('ai-status', 'Generating the valuation brief…');
    try {
      const d = await request(root.dataset.briefUrl, {});
      analyst(d.analyst);
      write('ai-status', d.analyst.ai_note || '');
    } catch (error) {
      write('ai-status', error.message);
    } finally {
      action('ai').disabled = false;
    }
  });
  action('refresh').addEventListener('click', load);
  action('reset').addEventListener('click', () => {
    if (pending) pending.abort();
    clearTimeout(timer);
    controls(state.model);
    renderModel(state.model);
    write('edit-status', 'Default assumptions restored.');
  });
  action('save-zones').addEventListener('click', () => edit(true));
  get('controls').addEventListener('input', () => edit());
  get('controls').addEventListener('submit', event => event.preventDefault());
  get('history-select').addEventListener('change', showHistorySelection);
  get('chart-mode').addEventListener('change', drawChart);
  load();
})();
