(() => {
  'use strict';
  const get = id => document.getElementById(id);
  const emit = (name, detail) => document.dispatchEvent(new CustomEvent(name, {detail}));
  const element = (tag, text, className) => {
    const el = document.createElement(tag);
    if (text != null) el.textContent = text;
    if (className) el.className = className;
    return el;
  };
  async function json(url) {
    const response = await fetch(url, {credentials: 'same-origin', cache: 'no-store'});
    const body = await response.json();
    if (!response.ok) throw new Error(body.error || 'Data is temporarily unavailable.');
    return body;
  }
  const signed = v => Number.isFinite(v) ? (v > 0 ? '+' : '') + v.toFixed(2) + '%' : 'Unavailable';
  const dollars = v => Number.isFinite(v) ? v.toLocaleString('en-US', {style: 'currency', currency: 'USD'}) : '—';
  const et = raw => {
    const d = new Date(typeof raw === 'number' && raw < 1e11 ? raw * 1000 : raw);
    return raw && Number.isFinite(d.valueOf()) ? d.toLocaleString('en-US', {timeZone: 'America/New_York'}) + ' ET' : '';
  };

  const panel = get('globe-intelligence');
  if (panel) {
    const grid = get('gi-cards'), status = get('gi-market-status');
    const search = get('gi-search'), group = get('gi-group'), slider = get('gi-frame');
    const dateInput = get('gi-date'), windowInput = get('gi-window'), play = get('gi-play'), markers = get('gi-markers');
    let rows = [], active = false, view = 'sectors', replay = null, generation = 0, playing = null;
    let replayRetry = null, quotePending = false, pinned = new Set();
    let lookup = '', searchNote = '', searchRows = [];
    const views = Array.from(panel.querySelectorAll('[data-gi-view]'));
    const isSector = r => r.group === 'Sectors';
    function emitPins(items) {
      emit('cmd27:etf-data', {items, replay: view === 'replay'});
    }
    function fillOptions() {
      if (group.options.length > 1) return;
      const names = new Set(rows.map(r => r.group));
      group.add(new Option('Pinned in orbit', 'pinned'));
      for (const name of names) group.add(new Option(name, name));
      const funds = [...rows].sort((a, b) => a.symbol.localeCompare(b.symbol));
      for (const row of funds) {
        const label = row.symbol + ' · ' + row.name;
        get('gi-fund').add(new Option(label, row.symbol));
        get('gi-peer').add(new Option(label, row.symbol));
      }
      get('gi-fund').value = 'HACK';
    }
    function addCard(row, benchmark) {
      const up = row.change_pct > 0, down = row.change_pct < 0;
      const tone = up ? 'gi-up' : down ? 'gi-down' : '';
      const card = element('button', null, 'gi-card ' + tone);
      card.type = 'button';
      card.dataset.fund = row.symbol;
      const head = element('span', null, 'gi-card-head');
      head.append(element('strong', row.symbol), element('span', signed(row.change_pct), 'gi-level ' + tone));
      card.append(head, element('small', row.name));
      if (Number.isFinite(benchmark) && Number.isFinite(row.change_pct) && row.symbol !== 'SPY') {
        const diff = row.change_pct - benchmark;
        card.append(element('small', (diff > 0 ? '+' : '') + diff.toFixed(2) + ' pp vs SPY'));
      }
      if (row.price != null && view !== 'replay') {
        card.append(element('small', [dollars(row.price), row.source, et(row.as_of)].filter(Boolean).join(' · ')));
      }
      card.addEventListener('click', () => {
        const orb = panel.parentElement.querySelector('[data-cc3d-orb]');
        if (orb) orb.scrollIntoView({block: 'nearest', behavior: 'auto'});
        emit('cmd27:focus', {symbol: row.symbol});
      });
      grid.append(card);
    }
    function draw() {
      if (!active) return;
      const focused = grid.contains(document.activeElement) ? document.activeElement.dataset.fund : null;
      grid.replaceChildren();
      if (view === 'replay') {
        const index = Number(slider.value);
        const frame = replay && replay.frames[index];
        get('gi-timeline').hidden = !frame;
        play.hidden = !frame;
        if (!frame) { emitPins([]); return; }
        const benchmark = frame.rows.SPY?.change_pct;
        get('gi-frame-date').textContent = frame.date;
        slider.setAttribute('aria-valuetext', frame.date);
        status.textContent = replay.start + ' → ' + frame.date + ' · ' + replay.source + ' · ' + replay.basis;
        const data = rows.filter(r => isSector(r) || r.symbol === 'SPY').map(row => {
          const bar = frame.rows[row.symbol] || {};
          return {...row, price: bar.price, change_pct: bar.change_pct, source: replay.source, replayDate: frame.date, as_of: null};
        });
        data.sort((a, b) => (b.change_pct ?? -Infinity) - (a.change_pct ?? -Infinity));
        data.forEach(row => addCard(row, benchmark));
        emitPins(data);
        return;
      }
      const query = search.value.trim().toLowerCase();
      const visible = [...rows, ...searchRows].filter(row => view === 'sectors' ? isSector(row) :
        (!group.value || (group.value === 'pinned' ? pinned.has(row.symbol) : group.value === row.group)) &&
        (!query || (row.symbol + ' ' + row.name).toLowerCase().includes(query)));
      visible.sort((a, b) => (b.change_pct ?? -Infinity) - (a.change_pct ?? -Infinity));
      const quoted = visible.filter(row => Number.isFinite(row.change_pct)).length;
      status.textContent = rows.length ? quoted + ' of ' + visible.length + ' showing quotes · As available by provider' : 'Loading ETF directory…';
      if (searchNote && view === 'directory') status.textContent += ' · ' + searchNote;
      if (!visible.length && rows.length) grid.append(element('p', group.value === 'pinned' && !query ?
        'Choose a fund on the globe and add it to your orbit.' : 'No ETFs match this search.'));
      const bench = rows.find(row => row.symbol === 'SPY');
      visible.forEach(row => {
        const comparable = view === 'sectors' && bench && row.session === bench.session &&
          Number.isFinite(row.as_of) && Number.isFinite(bench.as_of) && Math.abs(row.as_of - bench.as_of) <= 900;
        addCard(row, comparable ? bench.change_pct : null);
      });
      emitPins(visible);
      if (focused) grid.querySelector('[data-fund="' + CSS.escape(focused) + '"]')?.focus({preventScroll: true});
    }
    async function loadQuotes() {
      if (!active || quotePending) return;
      quotePending = true;
      try {
        const requested = lookup;
        const body = await json('/api/globe/etfs' + (requested ? '?' + new URLSearchParams({q: requested}) : ''));
        rows = body.rows;
        if (lookup === requested && requested) {
          searchRows = body.matches;
          searchNote = !body.search_configured ? 'Expanded ETF search is unavailable' :
            searchRows.length ? searchRows.length + ' additional ETF / ETP matches' : 'No additional matches from the provider';
        }
        fillOptions();
        draw();
      } catch {
        if (active && view !== 'replay') status.textContent = 'ETF quotes are temporarily unavailable.';
      } finally {
        quotePending = false;
      }
    }
    function stop() {
      clearInterval(playing);
      playing = null;
      play.textContent = 'Play replay';
    }
    async function loadReplay(retry = 0) {
      const token = ++generation;
      clearTimeout(replayRetry);
      stop();
      replay = null;
      draw();
      if (windowInput.value === 'date' && !dateInput.value) {
        status.textContent = 'Choose a start date to build the replay.';
        return;
      }
      status.textContent = 'Loading completed market sessions…';
      const params = new URLSearchParams({window: windowInput.value === 'date' ? '1m' : windowInput.value});
      if (windowInput.value === 'date') params.set('start', dateInput.value);
      try {
        const result = await json('/api/globe/replay?' + params);
        if (token !== generation || !active || view !== 'replay') return;
        if (result.loading && retry < 8) {
          status.textContent = 'Fetching historical sector closes…';
          replayRetry = setTimeout(() => loadReplay(retry + 1), 4000);
          return;
        }
        if (!result.frames.length) {
          status.textContent = 'Historical quotes are temporarily unavailable.';
          return;
        }
        replay = result;
        markers.replaceChildren(new Option('Jump to report date', ''));
        for (const marker of result.markers || []) {
          markers.add(new Option([marker.date, marker.ticker, marker.label].filter(Boolean).join(' · '), marker.date));
        }
        get('gi-markers-label').hidden = markers.options.length === 1;
        dateInput.min = result.earliest;
        dateInput.max = result.end;
        slider.max = result.frames.length - 1;
        slider.value = slider.max;
        draw();
      } catch (error) {
        if (token === generation && active && view === 'replay') status.textContent = error.message;
      }
    }
    for (const button of views) button.addEventListener('click', () => {
      stop();
      clearTimeout(replayRetry);
      ++generation;
      view = button.dataset.giView;
      for (const choice of views) choice.setAttribute('aria-pressed', choice === button);
      get('gi-directory').hidden = view !== 'directory';
      get('gi-replay').hidden = view !== 'replay';
      if (view === 'replay') loadReplay();
      else draw();
    });
    windowInput.addEventListener('change', () => {
      get('gi-date-label').hidden = windowInput.value !== 'date';
      loadReplay();
    });
    dateInput.addEventListener('change', () => loadReplay());
    markers.addEventListener('change', () => {
      if (!markers.value) return;
      windowInput.value = 'date';
      dateInput.value = markers.value;
      get('gi-date-label').hidden = false;
      loadReplay();
    });
    slider.addEventListener('input', () => { stop(); draw(); });
    play.addEventListener('click', () => {
      if (playing) { stop(); return; }
      if (slider.value === slider.max) slider.value = '0';
      play.textContent = 'Pause';
      draw();
      playing = setInterval(() => {
        if (Number(slider.value) >= Number(slider.max)) { stop(); return; }
        slider.value = String(Number(slider.value) + 1);
        draw();
      }, 420);
    });
    document.addEventListener('cmd27:orbit', event => {
      pinned = new Set(event.detail.tickers || []);
      if (active && view === 'directory' && group.value === 'pinned') draw();
    });
    get('gi-directory').addEventListener('submit', event => {
      event.preventDefault();
      const query = search.value.trim();
      if (query.length < 2 || quotePending) return;
      lookup = query;
      group.value = '';
      status.textContent = 'Searching the wider ETF / ETP directory…';
      loadQuotes();
    });
    search.addEventListener('input', () => {
      if (search.value.trim() !== lookup) { lookup = ''; searchNote = ''; searchRows = []; }
      draw();
    });
    group.addEventListener('change', draw);
    function mode(value) {
      active = value === 'etfs';
      panel.hidden = !active;
      if (!active) { ++generation; clearTimeout(replayRetry); stop(); return; }
      loadQuotes();
      if (view === 'replay') loadReplay();
      else draw();
    }
    document.addEventListener('cmd27:mode', event => mode(event.detail.mode));
    if (document.querySelector('#cmd27-mode [data-mode="etfs"][aria-pressed="true"]')) mode('etfs');
    setInterval(() => {
      if (active && !document.hidden && view !== 'replay') loadQuotes();
    }, 20000);

    get('gi-overlap-form').addEventListener('submit', async event => {
      event.preventDefault();
      const note = get('gi-overlap-status'), results = get('gi-overlap-result');
      const button = event.currentTarget.querySelector('button');
      const params = new URLSearchParams({fund: get('gi-fund').value, peer: get('gi-peer').value});
      results.replaceChildren();
      note.textContent = 'Checking dated fund holdings…';
      button.disabled = true;
      try {
        const data = await json('/api/wealth/etf-overlap?' + params);
        if (!data.sources[data.candidate]) {
          note.textContent = 'No verified holdings snapshot is available for ' + data.candidate + '.';
          return;
        }
        note.textContent = data.shared_pct != null
          ? signed(data.shared_pct).replace(/^\+/, '') + ' shared fund weight across published holdings.'
          : data.peer ? 'No verified holdings snapshot is available for ' + data.peer + '.'
          : (data.position_count ? 'Showing known overlap with your current positions.' : 'No priced portfolio positions are available.');
        for (const [symbol, source] of Object.entries(data.sources))
          results.append(element('p', [symbol, source.as_of, source.source, source.coverage_pct + '% weight covered'].join(' · ')));
        if (data.uncovered.length) results.append(element('p', 'Holdings unavailable for ' + data.uncovered.join(', ') + '. Exposure may be understated.'));
        if (!data.rows.length) {
          if (data.position_count || data.shared_pct != null) results.append(element('p', 'No overlap was found in the available holdings.'));
          return;
        }
        const table = element('table'), head = table.createTHead().insertRow();
        for (const label of ['Company', 'Fund weight', 'Shared weight', 'Direct', 'Via ETFs', 'Of portfolio'])
          head.append(element('th', label));
        const tbody = table.createTBody();
        for (const row of data.rows) {
          const tr = tbody.insertRow();
          for (const val of [row.ticker, row.weight_pct.toFixed(2) + '%',
            data.shared_pct != null ? row.shared_pct.toFixed(2) + '%' : '—',
            dollars(row.direct_value), dollars(row.indirect_value),
            row.portfolio_pct == null ? '—' : row.portfolio_pct.toFixed(2) + '%'])
            tr.append(element('td', val));
        }
        const wrapper = element('div', null, 'gi-table');
        wrapper.append(table); results.append(wrapper);
      } catch (error) {
        note.textContent = error.message;
      } finally {
        button.disabled = false;
      }
    });
  }
  const alerts = get('gi-analyst');
  if (alerts) {
    let fetching = false;
    alerts.addEventListener('toggle', async () => {
      if (!alerts.open || fetching) return;
      fetching = true;
      const status = get('gi-analyst-status'), list = get('gi-analyst-list');
      status.textContent = 'Checking analyst activity…';
      try {
        const data = await json('/api/watchlists/analyst-actions');
        status.textContent = !data.configured ? 'The analyst data provider is not configured.' :
          data.status || 'The first provider scan is pending.';
        list.replaceChildren();
        if (!data.items.length) list.append(element('li', 'No watchlist analyst actions have been recorded.'));
        for (const row of data.items) {
          const entry = element('li');
          const link = element('a', row.title);
          const url = new URL(row.url || '/notifications', location.origin);
          if (url.protocol === 'https:' || url.origin === location.origin) link.href = url.href;
          if (url.origin !== location.origin) { link.target = '_blank'; link.rel = 'noopener noreferrer'; }
          entry.append(link, element('div', row.body));
          list.append(entry);
        }
      } catch {
        status.textContent = 'Analyst actions are temporarily unavailable.';
      } finally {
        fetching = false;
      }
    });
  }
})();
