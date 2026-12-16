/* One company page. Keep the forms mounted when moving between views. */
(function () {
  'use strict';
  const root = document.querySelector('.tw[data-view]');
  if (!root) return;
  const links = Array.from(root.querySelectorAll('[data-section]'));
  const nav = root.querySelector('.tw-nav');
  const slot = root.querySelector('#bd-slot');
  const quote = root.querySelector('[data-live-price]');
  const menu = root.querySelector('.tw-links');
  document.addEventListener('click', event => {
    if (menu.open && !menu.contains(event.target)) menu.open = false;
  });
  menu.addEventListener('keydown', event => {
    if (event.key === 'Escape') {
      menu.open = false;
      menu.querySelector('summary').focus();
    }
  });
  const aliases = {'dollar-value':'overview', 'dcf-slot':'model', 'bt-slot':'zones', 'vm-slot':'methods',
    'sotp-slot':'segments', 'buy-price':'historical-prices'};
  function select(scroll) {
    const hash = location.hash.slice(1);
    const name = Object.prototype.hasOwnProperty.call(aliases, hash) ? aliases[hash] : hash;
    const target = name && document.getElementById(name);
    const pane = target && root.contains(target) && target.closest('[data-pane]');
    const view = pane ? pane.dataset.pane : links.some(a => a.dataset.section === name) ? name : 'overview';
    root.dataset.view = view;
    links.forEach(a => {
      if (a.dataset.section === view) a.setAttribute('aria-current', 'page');
      else a.removeAttribute('aria-current');
    });
    if (pane) {
      for (let el = target; el && el !== root; el = el.parentElement) {
        if (el.tagName === 'DETAILS') el.open = true;
      }
    }
    if (view === 'history') document.dispatchEvent(new Event('thesis:history'));
    if (scroll && (pane || nav.getBoundingClientRect().top < 100)) {
      (pane ? target : nav).scrollIntoView({block:'start'});
    }
  }
  window.addEventListener('hashchange', () => select(true));
  root.querySelectorAll('.vz-basis a').forEach(a => { a.hash = 'historical-prices'; });
  select(Boolean(location.hash));

  // All three horizontal bars share a zero baseline and one live quote marker.
  function plot() {
    const chart = slot.querySelector('[data-compare]');
    if (!chart) return;
    const market = Number(quote?.textContent.replace(/[$,\s]/g,'')) || Number(chart.dataset.compare);
    const rows = Array.from(chart.querySelectorAll('[data-amount]'));
    const max = Math.max(market, ...rows.map(row => Number(row.dataset.amount)));
    chart.querySelector('[data-market-key]').hidden = !(market > 0);
    if (!(max > 0)) return;
    chart.style.setProperty('--market', market > 0 ? (market / max * 100) + '%' : '-100%');
    rows.forEach(row => row.style.setProperty('--amount', (Number(row.dataset.amount) / max * 100) + '%'));
  }
  new MutationObserver(plot).observe(slot, {childList:true});
  if (quote) new MutationObserver(plot).observe(quote, {childList:true, characterData:true, subtree:true});
  plot();
})();
