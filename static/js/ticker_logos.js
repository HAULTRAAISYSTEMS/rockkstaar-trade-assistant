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
  var bad = {}, ok = {};
  try { bad = JSON.parse(sessionStorage.getItem('tkLogoBad') || '{}') || {}; } catch (e) { bad = {}; }
  try { ok = JSON.parse(sessionStorage.getItem('tkLogoOk') || '{}') || {}; } catch (e) { ok = {}; }
  var okSave = null;
  function remember(t, url) {
    ok[t] = url;
    clearTimeout(okSave);
    okSave = setTimeout(function () { try { sessionStorage.setItem('tkLogoOk', JSON.stringify(ok)); } catch (e) {} }, 500);
  }
  var css = '.tk-logo{display:inline-block;width:1.18em;height:1.18em;margin:0 .42em 0 0;vertical-align:-.22em;object-fit:contain;border-radius:3px;' +
    'filter:drop-shadow(0 0 1px rgba(255,255,255,.9)) drop-shadow(0 0 3px rgba(200,220,255,.25));opacity:0;transition:opacity .25s,transform .18s}' +
    '.tk-logo.is-in{opacity:1}.tk-logo.is-instant{transition:none}.has-tk-logo{white-space:nowrap}' +
    'a:hover .tk-logo,.cmd27-chip:hover .tk-logo{transform:scale(1.15) rotate(-4deg)}';

  function src(t) { return 'https://assets.parqet.com/logos/symbol/' + encodeURIComponent(t) + '?format=png'; }
  function fail(img, t) {
    if (!img.dataset.fbk) { img.dataset.fbk = '1'; img.src = 'https://financialmodelingprep.com/image-stock/' + encodeURIComponent(t) + '.png'; return; }
    bad[t] = 1;
    try { sessionStorage.setItem('tkLogoBad', JSON.stringify(bad)); } catch (e) {}
    var host = img.parentNode; img.remove(); if (host) host.classList.remove('has-tk-logo');
  }
  function firstText(host) {
    for (var n = host.firstChild; n; n = n.nextSibling) {
      if (n.nodeType === 3 && n.nodeValue.trim()) return n;
    }
    return null;
  }
  function mark(host, t) {
    if (!host) return;
    var have = host.querySelector(':scope > .tk-logo');
    t = (t || '').toUpperCase();
    if (have) { if (have.getAttribute('data-t') === t) return; have.remove(); host.classList.remove('has-tk-logo'); }
    if (host.querySelector('.tk-logo, .te-tk-mark') || (host.firstElementChild && host.firstElementChild.tagName === 'IMG')) return;
    if (!OK.test(t) || SKIP[t] || bad[t]) return;
    var img = document.createElement('img');
    img.className = 'tk-logo'; img.alt = ''; img.decoding = 'async';
    img.setAttribute('aria-hidden', 'true'); img.setAttribute('data-t', t);
    if (ok[t]) {
      // Seen before: show it straight away from the browser cache. Lists that
      // redraw every few seconds (orbit chips, movers) then never blink.
      img.className += ' is-in is-instant';
      img.src = ok[t];
      img.onerror = function () { delete ok[t]; fail(img, t); };
    } else {
      img.loading = 'lazy';
      img.onload = function () { if (img.naturalWidth < 4) { fail(img, t); return; } remember(t, img.src); img.classList.add('is-in'); };
      img.onerror = function () { fail(img, t); };
      img.src = src(t);
    }
    host.classList.add('has-tk-logo');
    host.insertBefore(img, firstText(host) || host.firstChild);
  }
  // A ticker holder: an element whose own leading text is the ticker.
  function holder(el) {
    var n = firstText(el); if (!n) return;
    var t = n.nodeValue.trim().split(/\s+/)[0].toUpperCase();
    if (OK.test(t)) mark(el, t);
  }
  // Ticker labels the app prints in its own classes (Terminal, stock pages,
  // research, setups board, quick mode, portfolio tables …).
  var HOLDERS = '.tw-sym-ticker,.tw-wl-sym,.tw-pos-sym,.detail-ticker,.th-symbol,.setup-tkr,.ec-ticker,' +
    '.lab-symbol,.cr-symbol,.intel-symbol,.schwab-pos-symbol,.sa-pos-sym,.tt-sym,.tt-ticker,.sent-ticker,.qd-chip-sym,' +
    '.dp-sym,.liq-report-ticker,.liq-flow-ticker,.lr-public-ticker,.lr-ticker,.jcell-ticker,.tp-sym,[data-tk-holder]';
  function tickerOf(a) {
    var h = a.getAttribute('href') || '', m = h.match(/\/stock\/([A-Za-z.\-]{1,8})(?:[/?#]|$)/) || h.match(/[?&]ticker=([A-Za-z.\-]{1,8})(?:&|#|$)/);
    return m ? decodeURIComponent(m[1]).toUpperCase() : '';
  }
  function skipZone(el) { return el.closest('.market-tape, .tw-tape, .hx-nav, nav, .te-ticker-row, .pp-card, [data-no-tk-logo]'); }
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
    root.querySelectorAll(HOLDERS).forEach(function (el) { if (!el.closest('.market-tape, .tw-tape, .te-ticker-row')) holder(el); });
    // A link that is just the ticker (no bold inside): the link itself.
    root.querySelectorAll('a[href*="/stock/"], a[href*="ticker="]').forEach(function (a) {
      if (a.firstElementChild && !a.querySelector(':scope > .tk-logo') || skipZone(a)) return;
      var t = tickerOf(a); if (!t) return;
      var txt = a.textContent.trim().toUpperCase();
      if (txt === t) mark(a, t);
    });
    // Inside a row tagged data-ticker="T": the first plain element reading exactly T.
    root.querySelectorAll('[data-ticker]').forEach(function (row) {
      if (skipZone(row) || row.querySelector('.tk-logo, .te-tk-mark')) return;
      var t = (row.getAttribute('data-ticker') || '').toUpperCase(); if (!OK.test(t)) return;
      var els = row.querySelectorAll('b, strong, span, div, td, a, h1, h2, h3, em');
      for (var i = 0; i < els.length; i++) {
        var el = els[i];
        if (el.children.length) continue;
        if (el.textContent.trim().toUpperCase() === t) { mark(el, t); break; }
      }
    });
    root.querySelectorAll('.cmd27-chip[data-ticker]>span:first-child').forEach(function (s) {
      mark(s, s.parentNode.getAttribute('data-ticker'));
    });
    root.querySelectorAll('[data-tk-logo]').forEach(function (el) {
      if (!skipZone(el) || el.closest('.pp-card')) mark(el, el.getAttribute('data-tk-logo'));
    });
  }
  // For code that draws tickers itself: mark synchronously, before the
  // element is measured and placed, so the logo is part of its size.
  window.TkLogo = { mark: mark };
  var queued = false;
  function soon() { if (queued) return; queued = true; requestAnimationFrame(function () { queued = false; scan(document.body); }); }
  function start() {
    var s = document.createElement('style'); s.id = 'tk-logo-css'; s.textContent = css; document.head.appendChild(s);
    scan(document.body);
    if (window.MutationObserver) new MutationObserver(soon).observe(document.body, { childList: true, subtree: true });
  }
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', start); else start();
})();
