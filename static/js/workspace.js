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
    let lastOpener, searchTimer, pendingSearch;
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
    function filter() {
      const value = query.value.trim();
      const lower = value.toLowerCase();
      const symbol = value.replace(/^\$/, '').toUpperCase();
      const matchesTool = destinations.some(a => a.textContent.toLowerCase().includes(lower));
      ticker.hidden = !/^[A-Z][A-Z0-9.-]{0,9}$/.test(symbol) || (matchesTool && !value.startsWith('$'));
      if (!ticker.hidden) {
        ticker.href = companyUrl(symbol);
        ticker.querySelector('strong').textContent = 'Research ' + symbol;
      }
      destinations.forEach(a => { a.hidden = !a.textContent.toLowerCase().includes(lower); });
      clearTimeout(searchTimer);
      pendingSearch?.abort();
      remote.replaceChildren();
      emptyState();
      if (value.length < 2 || matchesTool || value.startsWith('$')) return;
      searchTimer = setTimeout(async () => {
        const request = new AbortController();
        pendingSearch = request;
        try {
          const response = await fetch('/api/symbols/search?q=' + encodeURIComponent(value), {signal: request.signal});
          if (!response.ok) return;
          const data = await response.json();
          if (request.signal.aborted || !dialog.open) return;
          const found = (data.results || []).filter(row => row.name && /^[A-Z][A-Z0-9.\-]{0,9}$/.test(row.symbol));
          if (found.length && !found.some(row => row.symbol === symbol)) ticker.hidden = true;
          found.slice(0, 6).forEach(row => {
            if (!ticker.hidden && row.symbol === symbol) return;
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
        } catch (_) {}
      }, 220);
    }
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
  let pending = false;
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
    } catch (_) {
      label.textContent = 'SCHEDULE UNAVAILABLE'; badge.dataset.session = 'unknown';
    } finally { clearTimeout(timeout); pending = false; }
  }
  updateSession(); setInterval(updateSession, 60000);
  document.addEventListener('visibilitychange', updateSession);
})();
