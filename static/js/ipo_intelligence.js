(() => {
  if (window.tradestaarIpoInitialized) return;
  window.tradestaarIpoInitialized = true;
  const url = '/api/ipo-intelligence';
  const usd = new Intl.NumberFormat('en-US', {style: 'currency', currency: 'USD'});
  const qty = new Intl.NumberFormat('en-US');
  const money = value => value == null ? 'Unavailable' : usd.format(value);
  const percent = value => value == null ? 'Unavailable' : (value * 100).toFixed(1) + '%';
  const shares = value => value == null ? 'Unavailable' : qty.format(value);
  const statuses = {confirmed: 'Confirmed', conditional: 'Conditional', estimated: 'Estimated', disclosed: 'Disclosed'};

  function make(tag, text, className) {
    const item = document.createElement(tag);
    if (text != null) item.textContent = text;
    if (className) item.className = className;
    return item;
  }

  function link(text, href) {
    const node = make('a', text);
    node.href = href;
    return node;
  }

  async function request(path, body, signal) {
    const options = {cache: 'no-store', signal};
    if (body) Object.assign(options, {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body)});
    const response = await fetch(path, options);
    const data = await response.json().catch(() => ({}));
    if (!response.ok || !data.ok) throw new Error(data.error || 'IPO evidence is temporarily unavailable.');
    return data;
  }

  function figures(pairs) {
    const dl = make('dl', null, 'ipo-figures');
    for (const [name, value] of pairs) {
      const cell = make('div');
      cell.append(make('dt', name), make('dd', value));
      dl.append(cell);
    }
    return dl;
  }

  function listText(rows) {
    const list = make('ul');
    for (const line of rows) list.append(make('li', line));
    return list;
  }

  function countdown(event) {
    if (event.at) {
      const hours = Math.ceil((Date.parse(event.at) - Date.now()) / 3600000);
      if (hours <= 0) return 'Scheduled time passed';
      const d = Math.floor(hours / 24);
      return d ? d + 'd ' + (hours % 24) + 'h' : hours + 'h';
    }
    if (event.countdown != null) return event.countdown === 0 ? 'Today · time unverified' : event.countdown + ' days';
    return '';
  }

  function card(event, kinds, aiAvailable) {
    const article = make('article', null, 'ipo-card');
    const title = [event.ticker, event.issuer].filter(Boolean).join(' · ');
    const header = make('header');
    const heading = make('div');
    const name = make('h4');
    if (event.ticker) name.append(link(title, '/research?ticker=' + encodeURIComponent(event.ticker)));
    else name.textContent = title;
    const timing = make('small', [kinds[event.kind], event.date_label,
      event.date_label && !event.timing ? 'time unavailable' : null].filter(Boolean).join(' · '));
    const remaining = countdown(event);
    if (remaining) {
      const clock = make('time', ' · ' + remaining);
      if (event.at) {
        clock.dateTime = event.at;
        clock.dataset.ipoClock = event.at;
      }
      timing.append(clock);
    }
    heading.append(name, timing);
    const status = make('span', statuses[event.status] || 'Unverified', 'ipo-status');
    status.dataset.status = event.status;
    header.append(heading, status);
    article.append(header);
    if (event.deadline) article.append(make('p', 'Contractual backstop session ' + event.deadline + ' · actual release may occur earlier.'));
    if (event.date_note) article.append(make('p', event.date_note));
    if (event.dilution_note) article.append(make('p', event.dilution_note));
    if (event.groups?.length) article.append(make('small', event.groups.join(' · ')));
    if (event.kind !== 'ipo') {
      const rows = [[event.kind === 'offering' ? 'Existing shares offered' : event.kind === 'insider' ? 'Share sales reported' : 'Shares eligible',
        (event.share_basis === 'up to' && event.shares != null ? 'Up to ' : '') + shares(event.shares)]];
      if (event.kind === 'offering') {
        rows.push(['Issuer shares offered', shares(event.new_shares)]);
        if (event.public_shares != null) rows.push(['Shares offered to the public', shares(event.public_shares)]);
      }
      if (event.kind === 'unlock') rows.push(['As % of public float', percent(event.risk.float_pct)],
        ['Avg daily volume', shares(event.market.adv)]);
      article.append(figures(rows));
    }
    if (event.kind === 'unlock') {
      const meter = make('div', null, 'ipo-risk');
      const risk = event.risk;
      meter.append(make('strong', risk.level ? risk.level + ' · ' + risk.score + '/100' : 'Risk score unavailable'));
      if (risk.score != null) {
        const mark = make('progress');
        mark.max = 100;
        mark.value = risk.score;
        mark.setAttribute('aria-label', 'Potential selling pressure out of 100');
        meter.append(mark);
      }
      meter.append(make('small', risk.coverage + '% factor coverage' + (risk.provisional ? ' · provisional' : '')));
      const assumptions = make('details');
      assumptions.append(make('summary', 'Risk factors and weights'), listText(risk.factors.map(row =>
        row.name + ' (' + row.weight + '%) · ' + row.detail)));
      if (event.market.float_source && event.market.observed_at) {
        assumptions.append(make('small', 'Float source ' + event.market.float_source + ' · checked ' + event.market.observed_at.slice(0, 10)));
      }
      article.append(meter, assumptions);
    }
    const view = event.valuation;
    const model = make('details');
    model.append(make('summary', 'Intrinsic valuation & M.C.F.F.'), figures([
      ['Market price', money(view.price)], [view.research_only ? 'Intrinsic research estimate' : 'Intrinsic estimate', money(view.value)],
      ['Margin of safety', percent(view.measures?.margin_of_safety)], ['Valuation confidence', view.confidence],
      ['M.C.F.F.', view.quality || 'Not reviewed'],
    ]));
    if (view.quote_as_of) model.append(make('small', 'Quote date ' + view.quote_as_of));
    if (view.can_alert) {
      const thresholds = view.ladder.filter(row => [1000, 2000, 3000, 4000].includes(row.discount_bps));
      model.append(figures(thresholds.map(row => [row.discount_bps / 100 + '% discount', money(row.price)])));
      const reached = thresholds.filter(row => row.price != null && view.price <= row.price).at(-1);
      model.append(make('p', reached ? 'Within the ' + (reached.discount_bps / 100) + '% discount zone.' : 'Above the shown discount zones.'));
    } else {
      model.append(make('p', 'Buy prices withheld. ' + (view.entry_reasons?.[0] || 'Entry requires supported intrinsic value and four passing gates.')));
    }
    if (event.ticker) model.append(link('Open valuation workbench →', '/wealth/valuation?ticker=' + encodeURIComponent(event.ticker)));
    article.append(model);
    const research = make('details');
    research.append(make('summary', 'Research brief'), listText(event.brief));
    if (aiAvailable && event.ticker) {
      const button = make('button', 'Generate AI commentary');
      button.type = 'button';
      const notes = make('div');
      notes.setAttribute('role', 'status');
      button.addEventListener('click', async () => {
        button.disabled = true;
        notes.textContent = 'Reviewing event evidence…';
        try {
          const result = await request(url + '/brief', {ticker: event.ticker, id: event.id});
          notes.replaceChildren(make('small', result.by === 'ai' ? 'AI commentary' : 'Evidence summary'), listText(result.text));
        } catch (error) {
          notes.textContent = error.message;
        } finally {
          button.disabled = false;
        }
      });
      research.append(make('small', 'Uses your existing M.C.F.F. AI budget.'), make('br'), button, notes);
    }
    article.append(research, link('SEC source · filed ' + event.filed + ' ↗', event.url));
    return article;
  }

  function init(panel) {
    const filters = panel.querySelector('[data-ipo-filters]');
    const preferences = panel.querySelector('[data-ipo-preferences]');
    const status = panel.querySelector('[data-ipo-status]');
    const list = panel.querySelector('[data-ipo-list]');
    let pending;
    let loaded = false;
    let hydrated = false;

    async function load() {
      pending?.abort();
      const controller = new AbortController();
      pending = controller;
      status.textContent = 'Loading SEC filings…';
      const values = filters ? new FormData(filters) : new FormData();
      const ticker = panel.dataset.ipoTicker;
      if (ticker) values.set('ticker', ticker);
      const params = new URLSearchParams(Array.from(values).filter(([, value]) => value));
      try {
        const result = await request(url + '?' + params, null, controller.signal);
        if (preferences && !hydrated) {
          preferences.querySelectorAll('[name=leads]').forEach(input => { input.checked = result.preferences.leads.includes(Number(input.value)); });
          preferences.elements.discount.value = result.preferences.discount ?? '';
          hydrated = true;
        }
        let events = result.events;
        if (!filters) events = events.filter(event => event.kind !== 'insider' || event.countdown != null).slice(0, 8);
        list.replaceChildren();
        let last;
        for (const event of events) {
          const day = event.day || 'Waiting on a verified date';
          if (day !== last) list.append(make('h3', day, 'ipo-day'));
          last = day;
          list.append(card(event, result.kinds, result.ai_available));
        }
        status.textContent = events.length ? (result.last_scan ? 'SEC scan attempted ' + result.last_scan.slice(0, 10) : 'Showing saved SEC filing evidence') :
          'No sourced events match these filters. Some issuers do not publish a dated unlock schedule.';
        loaded = true;
      } catch (error) {
        if (error.name !== 'AbortError') {
          list.replaceChildren();
          const retry = make('button', 'Retry');
          retry.type = 'button';
          retry.addEventListener('click', load);
          list.append(retry);
          status.textContent = error.message;
        }
      }
    }

    filters?.addEventListener('submit', event => {
      event.preventDefault();
      load();
    });
    preferences?.addEventListener('submit', async event => {
      event.preventDefault();
      const values = new FormData(preferences);
      const output = preferences.querySelector('[data-ipo-pref-status]');
      output.textContent = 'Saving…';
      try {
        await request(url + '/preferences', {leads: values.getAll('leads').map(Number),
          discount: values.get('discount') ? Number(values.get('discount')) : null});
        output.textContent = 'Saved. Alerts will appear in your notification inbox.';
      } catch (error) {
        output.textContent = error.message;
      }
    });
    panel.addEventListener('toggle', () => { if (panel.open && !loaded) load(); });
    if (panel.open) load();
  }

  document.querySelectorAll('.ipo-panel').forEach(init);
  if (document.querySelector('.ipo-panel')) setInterval(() => {
    if (document.hidden) return;
    document.querySelectorAll('[data-ipo-clock]').forEach(clock => {
      clock.textContent = ' · ' + countdown({at: clock.dataset.ipoClock});
    });
  }, 60000);
})();
