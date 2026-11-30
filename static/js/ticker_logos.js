/* Company symbol beside every ticker, site-wide.
   Finds tickers the app already prints and puts the company's logo in front:
     · links to a stock (/stock/NVDA, ?ticker=NVDA) whose first bold text is the ticker
     · Command orbit chips (.cmd27-chip[data-ticker])
     · anything marked data-tk-logo="NVDA"
   The logo goes inside the ticker's own element, so no layout grid changes.
   Logos come from the same source as the market tape (Parqet, then FMP); a
   ticker with no logo shows nothing extra. Lists drawn later by live updates
   are picked up as they appear. */
(function () {
  var SKIP = { ES: 1, NQ: 1, YM: 1, RTY: 1, VIX: 1, CL: 1, GC: 1, SI: 1, DXY: 1, BTC: 1, ETH: 1, TNX: 1, US10Y: 1 };
  var OK = /^[A-Z]{1,5}([.\-][A-Z]{1,2})?$/;
  var bad = {};
  try { bad = JSON.parse(sessionStorage.getItem('tkLogoBad') || '{}') || {}; } catch (e) { bad = {}; }
  var css = '.tk-logo{display:inline-block;width:1.18em;height:1.18em;margin:0 .42em 0 0;vertical-align:-.22em;object-fit:contain;border-radius:3px;' +
    'filter:drop-shadow(0 0 1px rgba(255,255,255,.9)) drop-shadow(0 0 3px rgba(200,220,255,.25));opacity:0;transition:opacity .25s,transform .18s}' +
    '.tk-logo.is-in{opacity:1}.has-tk-logo{white-space:nowrap}' +
    'a:hover .tk-logo,.cmd27-chip:hover .tk-logo{transform:scale(1.15) rotate(-4deg)}';

  function src(t) { return 'https://assets.parqet.com/logos/symbol/' + encodeURIComponent(t) + '?format=png'; }
  function fail(img, t) {
    if (!img.dataset.fbk) { img.dataset.fbk = '1'; img.src = 'https://financialmodelingprep.com/image-stock/' + encodeURIComponent(t) + '.png'; return; }
    bad[t] = 1;
    try { sessionStorage.setItem('tkLogoBad', JSON.stringify(bad)); } catch (e) {}
    var host = img.parentNode; img.remove(); if (host) host.classList.remove('has-tk-logo');
  }
  function mark(host, t) {
    if (!host || host.querySelector('.tk-logo, .te-tk-mark, img')) return;
    t = (t || '').toUpperCase();
    if (!OK.test(t) || SKIP[t] || bad[t]) return;
    var img = document.createElement('img');
    img.className = 'tk-logo'; img.alt = ''; img.loading = 'lazy'; img.decoding = 'async';
    img.setAttribute('aria-hidden', 'true');
    img.onload = function () { if (img.naturalWidth < 4) { fail(img, t); return; } img.classList.add('is-in'); };
    img.onerror = function () { fail(img, t); };
    img.src = src(t);
    host.classList.add('has-tk-logo');
    host.insertBefore(img, host.firstChild);
  }
  function tickerOf(a) {
    var h = a.getAttribute('href') || '', m = h.match(/\/stock\/([A-Za-z.\-]{1,8})(?:[/?#]|$)/) || h.match(/[?&]ticker=([A-Za-z.\-]{1,8})(?:&|#|$)/);
    return m ? decodeURIComponent(m[1]).toUpperCase() : '';
  }
  function skipZone(el) { return el.closest('.market-tape, .hx-nav, nav, .te-ticker-row, .pp-card, [data-no-tk-logo]'); }
  function scan(root) {
    if (!root || !root.querySelectorAll) return;
    root.querySelectorAll('a[href*="/stock/"], a[href*="ticker="]').forEach(function (a) {
      if (a.getAttribute('data-tk-seen') || skipZone(a)) return;
      a.setAttribute('data-tk-seen', '1');
      var t = tickerOf(a); if (!t) return;
      var b = a.querySelector('b, strong');
      // The bold text has to be the ticker itself, and come first in the link.
      if (!b || b.textContent.trim().toUpperCase() !== t) return;
      var first = a.firstElementChild;
      if (first !== b && !(first && first.contains(b) && first.textContent.trim().toUpperCase().indexOf(t) === 0)) return;
      mark(b, t);
    });
    root.querySelectorAll('.cmd27-chip[data-ticker]>span:first-child').forEach(function (s) {
      mark(s, s.parentNode.getAttribute('data-ticker'));
    });
    root.querySelectorAll('[data-tk-logo]').forEach(function (el) {
      if (!skipZone(el) || el.closest('.pp-card')) mark(el, el.getAttribute('data-tk-logo'));
    });
  }
  var queued = false;
  function soon() { if (queued) return; queued = true; requestAnimationFrame(function () { queued = false; scan(document.body); }); }
  function start() {
    var s = document.createElement('style'); s.id = 'tk-logo-css'; s.textContent = css; document.head.appendChild(s);
    scan(document.body);
    if (window.MutationObserver) new MutationObserver(soon).observe(document.body, { childList: true, subtree: true });
  }
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', start); else start();
})();
