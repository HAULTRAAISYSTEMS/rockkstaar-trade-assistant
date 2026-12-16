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
    if (!response.ok) {
      const error = new Error(body.error || 'Data is temporarily unavailable.');
      error.status = response.status;
      throw error;
    }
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
    const target = get('gi-target'), pages = get('gi-pages'), go = get('gi-go');
    const heading = get('gi-heading'), orb = document.querySelector('[data-cc3d-orb]');
    let selection = '', memberRequest = 0, currentPage = 0, zoom = 1;
    let retryQuotes, retryMembers, warming = 0, autoFocus = false;
    const feedback = get('gi-feedback'), pin = get('gi-pin');
    function message(text) {
      feedback.hidden = !text;
      feedback.textContent = text;
    }
    function updatePin() {
      pin.hidden = !selection.startsWith('fund:');
      const symbol = selection.slice(5);
      pin.textContent = pinned.has(symbol) ? 'Remove ' + symbol + ' from orbit' : 'Pin ' + symbol + ' to orbit';
    }
    pin.addEventListener('click', () => emit('cmd27:orbit-toggle', {symbol: selection.slice(5)}));
    const zoomCmd = dir => emit('cmd27:zoom-cmd', {dir});
    const detailView = () => active && view !== 'replay' && view !== 'tape';
    function emitPins(items) {
      emit('cmd27:etf-data', {items, replay: view === 'replay', tape: view === 'tape'});
    }
    async function listChoices() {
      const menu = get('gi-lists');
      try {
        const data = await json('/api/globe/members');
        menu.replaceChildren();
        for (const list of data.lists) menu.append(new Option(list.name, 'list:' + list.id));
        if (!data.lists.length) menu.append(new Option('No saved watchlists', ''));
      } catch {
        menu.append(new Option('Watchlists unavailable', ''));
      }
    }
    function leaveDetails(reset = true) {
      ++memberRequest;
      clearTimeout(retryMembers);
      selection = '';
      if (autoFocus) target.value = '';
      autoFocus = false;
      message('');
      go.textContent = 'Zoom in';
      heading.textContent = 'Market';
      pages.hidden = true;
      if (reset) zoomCmd('reset');
    }
    function explore(key, auto = false) {
      if (!detailView() || !key) return;
      selection = key;
      autoFocus = auto;
      updatePin();
      target.value = key;
      go.textContent = '‹ Market';
      heading.textContent = target.selectedOptions[0]?.textContent || key.slice(5);
      get('gi-directory').hidden = true;
      grid.replaceChildren();
      pages.hidden = false;
      get('gi-range').textContent = '';
      get('gi-prev').disabled = get('gi-next').disabled = true;
      message('Loading stocks…');
      status.textContent = 'Loading stocks…';
      emit('cmd27:etf-data', {items: [], members: true, center: true});
      if (zoom < 1.2) zoomCmd('explore');
      loadMembers(0, true);
    }
    async function loadMembers(page, center, retry = 0) {
      if (!selection || !active) return;
      if (document.hidden && !center) {
        retryMembers = setTimeout(() => loadMembers(page, false, retry), 20000);
        return;
      }
      const token = ++memberRequest;
      clearTimeout(retryMembers);
      const [kind, id] = selection.split(':');
      const params = new URLSearchParams({[kind]: id, page});
      try {
        const data = await json('/api/globe/members?' + params);
        if (token !== memberRequest) return;
        currentPage = page;
        if (page > 0 && page * data.page_size >= data.total) {
          loadMembers(0, true);
          return;
        }
        const items = data.rows;
        message(items.length ? '' : 'This watchlist is empty.');
        const count = items.filter(r => Number.isFinite(r.change_pct)).length;
        const info = data.source ? [data.source, data.as_of, data.coverage_pct + '% of fund'] : ['My watchlist'];
        heading.textContent = data.name + (data.source ? ' · Holdings' : '');
        status.textContent = [...info, count + ' of ' + items.length + ' moves available'].join(' · ');
        get('gi-prev').disabled = page === 0;
        get('gi-next').disabled = (page + 1) * data.page_size >= data.total;
        const offset = page * data.page_size;
        get('gi-range').textContent = data.total ? (offset + 1) + '–' + (offset + items.length) + ' of ' + data.total : 'Empty watchlist';
        const focused = grid.contains(document.activeElement) ? document.activeElement.dataset.fund : null;
        grid.replaceChildren();
        for (const item of items) addCard(item, null, true);
        if (focused) grid.querySelector('[data-fund="' + CSS.escape(focused) + '"]')?.focus({preventScroll: true});
        emit('cmd27:etf-data', {items, members: true, center});
        retryMembers = setTimeout(() => loadMembers(page, false, retry + 1),
          count < items.length && retry < 3 ? 3500 : 20000);
      } catch (error) {
        if (token !== memberRequest) return;
        message(error.message);
        status.textContent = error.message + (grid.children.length ? ' Showing the last update.' : '');
        if (error.status === 404) {
          grid.replaceChildren();
          emit('cmd27:etf-data', {items: [], members: true});
          status.textContent = error.message;
        } else if (retry < 2) retryMembers = setTimeout(() => loadMembers(page, center, retry + 1), 30000);
      }
    }
    function back(reset = true) {
      leaveDetails(reset);
      get('gi-directory').hidden = view !== 'directory';
      draw();
      loadQuotes();
    }
    get('gi-back').addEventListener('click', () => back());
    get('gi-prev').addEventListener('click', () => loadMembers(currentPage - 1, true));
    get('gi-next').addEventListener('click', () => loadMembers(currentPage + 1, true));
    target.addEventListener('change', () => target.value ? explore(target.value) : back());
    go.addEventListener('click', () => {
      if (selection) back();
      else if (target.value) explore(target.value);
      else zoomCmd('in');
    });
    document.addEventListener('cmd27:explore', e => explore('fund:' + e.detail.symbol));
    document.addEventListener('cmd27:zoom-cmd', e => {
      if (e.detail.dir === 'reset' && selection) back(false);
    });
    document.addEventListener('cmd27:zoom', e => {
      zoom = e.detail.zoom;
      if (!detailView()) return;
      if (zoom <= 1.1 && e.detail.goal <= 1.1 && selection) back(false);
      else if (zoom >= 1.2 && e.detail.goal >= 1.2 && !selection && e.detail.nearest) {
        const auto = !target.value;
        const key = target.value || 'fund:' + e.detail.nearest;
        explore(key, auto);
      }
    });
    function fillOptions() {
      if (group.options.length > 1) return;
      const names = new Set(rows.map(r => r.group));
      group.add(new Option('Pinned in orbit', 'pinned'));
      for (const name of names) group.add(new Option(name, name));
      const funds = [...rows].sort((a, b) => a.symbol.localeCompare(b.symbol));
      for (const row of funds) {
        const label = row.symbol + ' · ' + row.name;
        get(isSector(row) ? 'gi-sectors' : 'gi-funds').append(new Option(label, 'fund:' + row.symbol));
        get('gi-fund').add(new Option(label, row.symbol));
        get('gi-peer').add(new Option(label, row.symbol));
      }
      get('gi-fund').value = 'HACK';
    }
    function addCard(row, benchmark, member = false) {
      const up = row.change_pct > 0, down = row.change_pct < 0;
      const tone = up ? 'gi-up' : down ? 'gi-down' : '';
      const card = element('button', null, 'gi-card ' + tone);
      card.type = 'button';
      card.dataset.fund = row.symbol;
      const head = element('span', null, 'gi-card-head');
      head.append(element('strong', row.symbol), element('span', signed(row.change_pct), 'gi-level ' + tone));
      card.append(head);
      if (row.name) card.append(element('small', row.name));
      if (Number.isFinite(row.weight_pct)) card.append(element('small', row.weight_pct.toFixed(2) + '% of fund'));
      if (!member && view !== 'replay') card.title = 'Explore ' + row.symbol + ' holdings';
      if (Number.isFinite(benchmark) && Number.isFinite(row.change_pct) && row.symbol !== 'SPY') {
        const diff = row.change_pct - benchmark;
        card.append(element('small', (diff > 0 ? '+' : '') + diff.toFixed(2) + ' pp vs SPY'));
      }
      if (row.price != null && view !== 'replay') {
        card.append(element('small', [dollars(row.price), row.source, et(row.as_of)].filter(Boolean).join(' · ')));
      }
      card.addEventListener('click', () => {
        if (orb) orb.scrollIntoView({block: 'nearest', behavior: 'auto'});
        if (member || view === 'replay') emit('cmd27:focus', {symbol: row.symbol});
        else explore('fund:' + row.symbol);
      });
      grid.append(card);
    }
    function draw() {
      if (!active || selection) return;
      const focused = grid.contains(document.activeElement) ? document.activeElement.dataset.fund : null;
      grid.replaceChildren();
      if (view === 'tape') {
        status.textContent = 'Live tape · zoom into sectors to see individual symbols.';
        emitPins([]);
        return;
      }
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
      if (!quoted && visible.length) status.textContent = warming < 4 ? 'Refreshing quotes…' : 'Quotes unavailable · retrying automatically';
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
      if (!active || quotePending || document.hidden) return;
      clearTimeout(retryQuotes);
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
        if (rows.some(r => isSector(r) && !Number.isFinite(r.change_pct)) && warming++ < 4)
          retryQuotes = setTimeout(loadQuotes, 3500);
        if (rows.every(r => !isSector(r) || Number.isFinite(r.change_pct))) warming = 0;
        draw();
      } catch {
        if (active && !selection && view !== 'replay' && view !== 'tape') status.textContent = 'ETF quotes are temporarily unavailable.';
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
      leaveDetails();
      target.value = '';
      view = button.dataset.giView;
      get('gi-lens').hidden = !detailView();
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
      updatePin();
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
      active = value === 'market';
      leaveDetails();
      get('gi-lens').hidden = !detailView();
      get('gi-directory').hidden = view !== 'directory';
      panel.hidden = !active;
      if (!active) { ++generation; clearTimeout(replayRetry); stop(); return; }
      loadQuotes();
      if (view === 'replay') loadReplay();
      else draw();
    }
    document.addEventListener('cmd27:mode', event => mode(event.detail.mode));
    document.addEventListener('visibilitychange', () => {
      if (!document.hidden && active && !selection && detailView()) loadQuotes();
    });
    listChoices();
    mode('market');
    setInterval(() => {
      if (active && !document.hidden && !selection && view !== 'replay' && view !== 'tape') loadQuotes();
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
