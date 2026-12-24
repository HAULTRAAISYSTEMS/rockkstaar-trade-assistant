/* Shared, keyboard-accessible navigation. No provider calls or fabricated prices. */
(function () {
  'use strict';
  const contents = document.querySelector('.page-contents');
  if (contents) {
    contents.addEventListener('click', event => {
      const link = event.target.closest('a[href^="#"]');
      if (!link || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
      const target = document.getElementById(link.hash.slice(1));
      if (!target) return;
      for (let element = target; element; element = element.parentElement) {
        if (element.tagName === 'DETAILS') element.open = true;
      }
      contents.open = false;
    });
  }
  // Recently opened companies: remembered per user in this browser, newest
  // first, so a stock you looked at is one click away from the search box.
  const RECENT_MAX = 8;
  const dlg0 = document.getElementById('workspace-search');
  const recentKey = 'tradestaar.recent.' + ((dlg0 && dlg0.dataset.user) || 'local');
  function recentList() {
    try { const v = JSON.parse(localStorage.getItem(recentKey) || '[]'); return Array.isArray(v) ? v.filter(x => x && x.s) : []; }
    catch (_) { return []; }
  }
  function rememberTicker(symbol, name) {
    symbol = String(symbol || '').trim().toUpperCase();
    if (!/^[A-Z][A-Z0-9.-]{0,9}$/.test(symbol)) return;
    const prev = recentList().find(x => x.s === symbol);
    const list = [{s: symbol, n: name || (prev && prev.n) || ''}].concat(recentList().filter(x => x.s !== symbol)).slice(0, RECENT_MAX);
    try { localStorage.setItem(recentKey, JSON.stringify(list)); } catch (_) {}
  }
  function clearRecent() { try { localStorage.removeItem(recentKey); } catch (_) {} }
  window.__wsRecent = {list: recentList, remember: rememberTicker, clear: clearRecent};   // exposed for tests
  try {
    const t = new URLSearchParams(location.search).get('ticker');
    if (t) rememberTicker(t, (document.querySelector('[data-company-name]') || {}).dataset?.companyName);
  } catch (_) {}
  // A tool matches when the query starts one of its words. Substring matching
  // across the joined title and description made "app" match "RoadmAP Plan",
  // which hid the AppLovin ticker (APP).
  function toolMatches(anchor, lower) {
    const parts = Array.from(anchor.children).map(n => n.textContent || '');
    const text = (parts.length ? parts.join(' ') : anchor.textContent || '').toLowerCase();
    return text.split(/[^a-z0-9.$&-]+/).some(word => word.startsWith(lower)) || text.includes(lower) && lower.includes(' ');
  }
  // True when the typed word (4+ letters) is exactly one of a tool's title words, e.g. "radar" or "macro".
  function toolTitleWord(lower, tools) {
    if (lower.replace(/^\$/, '').length < 4 || lower.startsWith('$')) return false;
    return tools.some(a => {
      const title = (a.children[0] ? a.children[0].textContent : '').toLowerCase();
      return title.split(/[^a-z0-9.&-]+/).includes(lower);
    });
  }
  // The research page's own ticker box gets the same list as a dropdown.
  const labTicker = document.getElementById('lab-ticker');
  if (labTicker && recentList().length) {
    const dl = document.createElement('datalist');
    dl.id = 'lab-ticker-recent';
    recentList().forEach(x => { const o = document.createElement('option'); o.value = x.s; if (x.n) o.label = x.n; dl.append(o); });
    labTicker.after(dl);
    labTicker.setAttribute('list', dl.id);
  }

  const dialog = document.getElementById('workspace-search');
  if (dialog) {
    const query = document.getElementById('workspace-query');
    const ticker = document.getElementById('workspace-ticker');
    const mode = document.getElementById('workspace-mode');
    const remote = document.getElementById('workspace-company-results');
    const resultList = document.getElementById('workspace-results');
    const destinations = Array.from(dialog.querySelectorAll('[data-workspace-destination]'));
    const key = 'tradestaar.workspaceMode.' + dialog.dataset.user;
    const links = () => Array.from(resultList.querySelectorAll('a')).filter(a => !a.hidden);
    let lastOpener, searchTimer, pendingSearch, searching = false, enterWaiting = false, enterTimer, lookupTimedOut = false;
    try {
      const saved = localStorage.getItem(key);
      if ([...mode.options].some(option => option.value === saved)) mode.value = saved;
    } catch (_) {}
    function updateMode() {
      const label = mode.selectedOptions[0].text;
      dialog.dataset.workspaceMode = mode.value;
      document.querySelectorAll('[data-workspace-mode-links]').forEach(el => {
        el.hidden = el.dataset.workspaceModeLinks !== mode.value;
        el.parentElement.dataset.workspaceMode = mode.value;
      });
      document.querySelectorAll('[data-workspace-mode-label]').forEach(el => { el.textContent = label; });
      destinations.filter(a => a.dataset.mode === mode.value).forEach(a => resultList.append(a));
      destinations.filter(a => a.dataset.mode !== mode.value).forEach(a => resultList.append(a));
    }
    function emptyState() {
      document.getElementById('workspace-empty').hidden = links().length > 0;
    }
    function companyUrl(symbol) {
      return ticker.dataset.researchUrl + '?ticker=' + encodeURIComponent(symbol);
    }
    // Company jumps: every part of a company's page, reachable from search.
    // A topic word after the company ("tesla shares", "amd buy price") puts
    // that destination first so Enter opens it.
    const jumpsBox = document.getElementById('workspace-company-jumps');
    const JUMPS = [
      {key: 'card', label: 'Report card', hint: 'Growth, quality grade, red flags, peers', words: ['report', 'card', 'grade', 'quality', 'good', 'growing', 'growth', 'flags', 'red'],
       url: s => companyUrl(s) + '#report-card'},
      {key: 'buy', label: 'Buy price', hint: 'Where to buy and when to load the boat', words: ['buy', 'price', 'entry', 'load', 'boat', 'tranche', 'support', 'dip', 'discount'],
       url: s => dialog.dataset.thesisUrl + '?ticker=' + encodeURIComponent(s) + '#buy-price'},
      {key: 'ladder', label: 'Value & price ladder', hint: 'Fair value, zones and thesis', words: ['value', 'valuation', 'ladder', 'zone', 'zones', 'thesis', 'fair', 'worth', 'price', 'target', 'targets'],
       url: s => dialog.dataset.thesisUrl + '?ticker=' + encodeURIComponent(s)},
      {key: 'shares', label: 'Shares & buybacks', hint: 'Shares outstanding, dilution or buybacks', words: ['shares', 'share', 'dilution', 'buyback', 'buybacks', 'outstanding', 'float'],
       url: s => companyUrl(s) + '#shares'},
      {key: 'history', label: '20-year history', hint: 'Revenue, cash flow and per-share by year', words: ['history', 'revenue', 'sales', 'years', 'annual', 'yearly', 'cash', 'fcf'],
       url: s => companyUrl(s) + '#history'},
      {key: 'checks', label: 'Seven Checks · P/E · PEG', hint: 'Latest quarter graded', words: ['peg', 'pe', 'p/e', 'checks', 'quarter', 'quarterly', 'eps', 'earnings'],
       url: s => dialog.dataset.checksUrl + '?ticker=' + encodeURIComponent(s) + '&tab=quarter'},
      {key: 'peers', label: 'Peers', hint: 'Against its industry', words: ['peers', 'peer', 'competitors', 'compare', 'industry'],
       url: s => companyUrl(s) + '#peers'},
    ];
    const FILLER = ['the', 'a', 'an', 'of', 'and', 'to', 'its', 'my', 'for', 'per', '&', 'vs'];
    function splitTopic(value) {
      const words = value.trim().split(/\s+/);
      const topicWords = [];
      const isTopic = w => JUMPS.some(j => j.words.includes(w));
      // Peel topic words (and the small words between them) off the end:
      // "nvda load the boat" → company "nvda", topic words load + boat.
      while (words.length > 1) {
        const w = words[words.length - 1].toLowerCase().replace(/[?.,!]+$/, '');
        if (!isTopic(w) && !FILLER.includes(w)) break;
        words.pop();
        if (isTopic(w)) topicWords.unshift(w);
      }
      // Nothing but tool words ("report card", "buy price", "shares"): a tool
      // with no company. Treating the leftover word as a company turned
      // "report card" into MRPT and "buy price" into BBY. Short single words
      // (PEG, PE) stay tickers; "$PEG" always means the ticker.
      const last = (words[0] || '').toLowerCase().replace(/[?.,!]+$/, '');
      if (words.length === 1 && isTopic(last) && !value.trim().startsWith('$') && (topicWords.length || last.length >= 4)) {
        topicWords.unshift(last);
        let topic = null, best = 0;
        JUMPS.forEach(j => { const n = topicWords.filter(w => j.words.includes(w)).length; if (n > best) { best = n; topic = j; } });
        return {company: '', topic, toolOnly: true};
      }
      if (!topicWords.length) return {company: value.trim(), topic: null};
      // The destination matching the most words wins; ties go to list order.
      let topic = null, best = 0;
      JUMPS.forEach(j => { const n = topicWords.filter(w => j.words.includes(w)).length; if (n > best) { best = n; topic = j; } });
      return {company: words.join(' '), topic};
    }
    window.__wsSplitTopic = splitTopic;   // exposed for tests
    // A jump into the page that's already open only changes the #hash, which
    // a browser doesn't treat as navigation — the search stayed open over the
    // page and nothing seemed to happen. Close it and scroll there instead.
    jumpsBox.addEventListener('click', event => {
      const a = event.target.closest && event.target.closest('a[href]');
      if (!a) return;
      const url = new URL(a.href, location.href);
      if (url.pathname !== location.pathname || url.search !== location.search) return;
      event.preventDefault();
      dialog.close();
      const hash = url.hash.slice(1);
      history.replaceState(null, '', url.pathname + url.search + url.hash);
      if (typeof window.labJump === 'function') window.labJump(hash);
      else if (hash) document.getElementById(hash)?.scrollIntoView({behavior: 'smooth', block: 'start'});
      else window.scrollTo({top: 0, behavior: 'smooth'});
    });
    const peeks = {};
    function renderJumps(symbol, name, topic) {
      jumpsBox.replaceChildren();
      jumpsBox.hidden = false;
      const head = document.createElement('div');
      head.className = 'workspace-jumps-head';
      const title = document.createElement('strong');
      title.textContent = symbol + (name ? ' · ' + name : '');
      const peek = document.createElement('small');
      peek.className = 'workspace-peek';
      head.append(title, peek);
      jumpsBox.append(head);
      const order = topic ? [topic].concat(JUMPS.filter(j => j !== topic)) : JUMPS;
      const grid = document.createElement('div');
      grid.className = 'workspace-jumps-grid';
      order.forEach((j, i) => {
        const a = document.createElement('a');
        a.href = j.url(symbol);
        if (i === 0 && topic) a.className = 'is-topic';
        const b = document.createElement('b'); b.textContent = j.label;
        const sm = document.createElement('small'); sm.textContent = j.hint;
        a.append(b, sm);
        grid.append(a);
      });
      jumpsBox.append(grid);
      const show = d => {
        if (!d || !d.cached) { peek.textContent = 'Open to load its filings'; return; }
        if (d.name && !name) title.textContent = symbol + ' · ' + d.name;
        peek.textContent = [d.grade ? 'Quality ' + d.grade : null, d.sales, d.shares ? d.shares + ' shares' + (d.share_trend ? ' (' + d.share_trend.toLowerCase() + ')' : '') : null].filter(Boolean).join(' · ') || 'Open to load its filings';
      };
      if (peeks[symbol]) show(peeks[symbol]);
      else fetch('/api/company-peek/' + encodeURIComponent(symbol)).then(r => r.ok ? r.json() : null)
        .then(d => { peeks[symbol] = d; if (title.textContent.startsWith(symbol)) show(d); }).catch(() => {});
    }
    function filter() {
      enterWaiting = false;
      const raw = query.value.trim();
      // A tool's own name ("Seven Checks") is a tool, not company + topic.
      const toolNamed = raw.length > 2 && destinations.some(a => a.textContent.toLowerCase().includes(raw.toLowerCase()));
      const parsed = toolNamed ? {company: raw, topic: null} : splitTopic(raw);
      if (parsed.toolOnly) {
        // A tool with no company: use the company already open, or ask for one.
        clearTimeout(searchTimer);
        pendingSearch?.abort();
        remote.replaceChildren();
        searching = false;
        ticker.hidden = true;
        destinations.forEach(a => { a.hidden = !a.textContent.toLowerCase().includes(raw.toLowerCase()); });
        const current = (new URLSearchParams(location.search).get('ticker') || dialog.dataset.ticker || '').trim().toUpperCase();
        if (/^[A-Z][A-Z0-9.-]{0,9}$/.test(current)) {
          renderJumps(current, '', parsed.topic);
        } else {
          jumpsBox.hidden = false;
          const ask = document.createElement('p');
          ask.className = 'workspace-peek';
          ask.textContent = 'Which company? Add a ticker or name — e.g. “NVDA ' + raw.toLowerCase() + '”.'
            + (/^[A-Za-z]{4,}$/.test(raw) ? ' To open the ticker ' + raw.toUpperCase() + ', type $' + raw.toUpperCase() + '.' : '');
          jumpsBox.replaceChildren(ask);
        }
        emptyState();
        return;
      }
      const value = parsed.topic ? parsed.company : raw;
      const lower = raw.toLowerCase();
      const symbol = value.replace(/^\$/, '').toUpperCase();
      // A short ticker-like entry ("de", "cat", "ter") is a company first. Tools only win when the whole word is a
      // tool's own title word ("radar", "macro"), never because it starts one or sits in a description ("device").
      const tickerLike = /^\$?[A-Za-z]{1,5}$/.test(raw);
      const matchesTool = !parsed.topic && (tickerLike ? toolTitleWord(lower, destinations) : destinations.some(a => toolMatches(a, lower)));
      jumpsBox.hidden = true; jumpsBox.replaceChildren();
      ticker.hidden = !/^[A-Z][A-Z0-9.-]{0,9}$/.test(symbol) || (matchesTool && !value.startsWith('$'));
      const exact = !ticker.hidden;
      // Five or more letters is usually a company name ("tesla", "apple"),
      // not a ticker: wait for the name lookup instead of opening TESLA.
      const looksLikeName = /^[A-Za-z]{5,}$/.test(value);
      if (exact && !looksLikeName) renderJumps(symbol, '', parsed.topic);
      if (exact && looksLikeName) {
        jumpsBox.hidden = false;
        const wait = document.createElement('p');
        wait.className = 'workspace-peek';
        wait.textContent = 'Looking up “' + value + '”…';
        jumpsBox.replaceChildren(wait);
      }
      if (exact) ticker.hidden = true;
      if (!ticker.hidden) {
        ticker.href = companyUrl(symbol);
        ticker.querySelector('strong').textContent = 'Research ' + symbol;
      }
      destinations.forEach(a => { a.hidden = parsed.topic ? true : !toolMatches(a, lower); });
      clearTimeout(searchTimer);
      pendingSearch?.abort();
      remote.replaceChildren();
      emptyState();
      searching = false;
      if (!raw) { renderRecent(); return; }
      if (value.length < 2 || matchesTool || value.startsWith('$')) return;
      searching = true;
      searchTimer = setTimeout(async () => {
        const request = new AbortController();
        pendingSearch = request;
        // A slow or hung name lookup must never freeze the dialog: give up after 6 s.
        lookupTimedOut = false;
        const giveUp = setTimeout(() => { lookupTimedOut = true; request.abort(); }, 6000);
        try {
          const response = await fetch('/api/symbols/search?q=' + encodeURIComponent(value), {signal: request.signal});
          if (!response.ok) throw new Error('search ' + response.status);
          const data = await response.json();
          if (request.signal.aborted || !dialog.open) return;
          const found = (data.results || []).filter(row => row.name && /^[A-Z][A-Z0-9.\-]{0,9}$/.test(row.symbol));
          if (found.length && !found.some(row => row.symbol === symbol)) { ticker.hidden = true; }
          // A company name ("tesla") gets the jump list for the best match.
          const best = found.find(row => row.symbol === symbol) || found[0];
          if (best) renderJumps(best.symbol, best.name, parsed.topic);
          else if (exact && looksLikeName) renderJumps(symbol, '', parsed.topic);   // no name match: try it as a ticker
          found.slice(0, 6).forEach(row => {
            if (best && row.symbol === best.symbol) return;
            const link = document.createElement('a');
            link.href = companyUrl(row.symbol);
            const name = document.createElement('strong');
            name.textContent = row.symbol;
            const company = document.createElement('small');
            company.textContent = row.name;
            link.append(name, company);
            remote.append(link);
          });
          emptyState();
        } catch (_) {
          if (exact && looksLikeName && (!request.signal.aborted || lookupTimedOut)) renderJumps(symbol, '', parsed.topic);
        } finally {
          clearTimeout(giveUp);
          if (pendingSearch === request) {
            searching = false;
            // Enter pressed while the name was still being looked up.
            if (enterWaiting && dialog.open) { enterWaiting = false; links()[0]?.click(); }
          }
        }
      }, 220);
    }
    function renderRecent() {
      const items = recentList();
      if (!items.length) return;
      const head = document.createElement('div');
      head.className = 'workspace-recent-head';
      const label = document.createElement('strong');
      label.textContent = 'Recent';
      const clear = document.createElement('button');
      clear.type = 'button';
      clear.className = 'workspace-recent-clear';
      clear.textContent = 'Clear';
      clear.addEventListener('click', e => { e.preventDefault(); clearRecent(); remote.replaceChildren(); query.focus(); });
      head.append(label, clear);
      remote.append(head);
      items.forEach(x => {
        const link = document.createElement('a');
        link.href = companyUrl(x.s);
        link.className = 'workspace-recent';
        const name = document.createElement('strong');
        name.textContent = x.s;
        const company = document.createElement('small');
        company.textContent = x.n || 'Recently viewed';
        link.append(name, company);
        remote.append(link);
      });
      emptyState();
    }
    // Opening a company from search remembers it too (name included).
    resultList.addEventListener('click', event => {
      const a = event.target.closest && event.target.closest('a[href]');
      if (!a) return;
      try {
        const t = new URL(a.href, location.href).searchParams.get('ticker');
        if (t) rememberTicker(t, a.querySelector('small')?.textContent && !/^Open |Recently viewed/.test(a.querySelector('small').textContent) ? a.querySelector('small').textContent : '');
      } catch (_) {}
    });
    function open(trigger) {
      if (dialog.open) return;
      lastOpener = trigger?.closest('details')?.querySelector('summary') || trigger;
      document.querySelectorAll('.elite-navbar details[open], .nav-phone-tools details[open]').forEach(el => { el.open = false; });
      query.value = '';
      filter();
      dialog.showModal();
      (trigger?.hasAttribute('data-open-mode') ? mode : query).focus();
    }
    updateMode();
    mode.addEventListener('change', () => {
      try { localStorage.setItem(key, mode.value); } catch (_) {}
      updateMode();
      filter();
    });
    document.querySelectorAll('#workspace-search-open, [data-workspace-open]').forEach(trigger => {
      trigger.addEventListener('click', () => open(trigger));
    });
    document.getElementById('workspace-search-close').addEventListener('click', () => dialog.close());
    dialog.addEventListener('close', () => {
      enterWaiting = false; clearTimeout(enterTimer);
      clearTimeout(searchTimer);
      pendingSearch?.abort();
      lastOpener?.focus();
    });
    dialog.addEventListener('click', event => { if (event.target === dialog) {
      const r = dialog.getBoundingClientRect();
      if (event.clientX < r.left || event.clientX > r.right || event.clientY < r.top || event.clientY > r.bottom) dialog.close();
    }});
    query.addEventListener('input', filter);
    dialog.addEventListener('keydown', event => {
      if (event.target === mode) return;
      const items = links();
      if (event.key === 'Enter' && event.target === query && searching) {
        // Wait briefly for the company-name lookup, then open the first result anyway.
        event.preventDefault(); enterWaiting = true;
        clearTimeout(enterTimer);
        enterTimer = setTimeout(() => { if (enterWaiting && dialog.open) { enterWaiting = false; links()[0]?.click(); } }, 2500);
        return;
      }
      if (event.key === 'Enter' && event.target === query && items.length) { event.preventDefault(); items[0].click(); }
      if ((event.key === 'ArrowDown' || event.key === 'ArrowUp') && items.length) {
        event.preventDefault();
        const index = items.indexOf(document.activeElement);
        const next = index < 0 ? (event.key === 'ArrowDown' ? 0 : items.length - 1) : (index + (event.key === 'ArrowDown' ? 1 : -1) + items.length) % items.length;
        items[next].focus();
      }
    });
    document.addEventListener('keydown', event => {
      if (event.key !== '/' || event.ctrlKey || event.metaKey || event.altKey || event.isComposing || dialog.open) return;
      if (event.target.closest('input,textarea,select,[contenteditable="true"],[role="textbox"]') || document.querySelector('dialog[open]')) return;
      event.preventDefault(); open(document.activeElement);
    });
  }
  const badge = document.getElementById('nav-live-indicator');
  const label = document.getElementById('nav-live-label');
  let pending = false, known = false;       // known: a real answer has been shown, keep it through a failed check
  async function updateSession() {
    if (!badge || !label || document.hidden || pending) return;
    pending = true;
    const controller = new AbortController();
    const timeout = setTimeout(() => controller.abort(), 8000);
    try {
      const response = await fetch('/api/session-status', {signal: controller.signal, cache: 'no-store'});
      if (!response.ok) throw new Error('Unavailable');
      const status = await response.json();
      label.textContent = status.label || 'SCHEDULE UNAVAILABLE';
      badge.dataset.session = status.session || 'unknown';
      badge.title = (status.basis || '') + (status.early_close ? ' · Early close today' : '');
      known = !!status.known;
    } catch (_) {
      // A failed check (a deploy restarting, a dropped connection) is not "the schedule is unavailable". Keep the last
      // real answer, say we are reconnecting only if there never was one, and try again soon instead of in a minute.
      if (!known) { label.textContent = 'CHECKING SESSION…'; badge.dataset.session = 'unknown'; }
      setTimeout(updateSession, 10000);
    } finally { clearTimeout(timeout); pending = false; }
  }
  updateSession(); setInterval(updateSession, 60000);
  document.addEventListener('visibilitychange', updateSession);
})();
