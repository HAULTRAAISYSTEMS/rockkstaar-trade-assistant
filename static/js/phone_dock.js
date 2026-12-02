/* Phone dock + glide tabs. See static/css/phone_dock.css.
   ≤760px only: moves Account / Tools into the search bar (they sat in a row
   painted underneath the fixed 3D scene, so the top of the page read as
   empty space), puts the index tape under the bar, publishes the dock height
   for sticky tabs, and slides a lens to the active tab in every tab bar. */
(function () {
  'use strict';
  var mq = window.matchMedia('(max-width: 760px)');
  var root = document.documentElement;
  var moved = false;

  function dock() {
    var bar = document.querySelector('.workspace-bar');
    var tools = document.querySelector('.nav-phone-tools');
    if (!bar || !bar.offsetParent || !mq.matches) return false;   // terminal hides the bar: leave its row alone
    if (!moved && tools) {
      var account = tools.querySelector('.nav-phone-account');
      var sections = tools.querySelector('.nav-phone-sections');
      var search = bar.querySelector('.workspace-search-open');
      if (account) { account.classList.add('dock-btn'); bar.insertBefore(account, bar.firstChild); }
      if (sections && search) {
        sections.classList.add('dock-btn');
        var s = sections.querySelector('summary');
        if (s) s.setAttribute('aria-label', s.textContent.trim());
        search.parentNode.insertBefore(sections, search.nextSibling);
      }
      var a = account && account.querySelector('summary');
      if (a) a.setAttribute('aria-label', 'Account');
      tools.classList.add('is-moved');
      var tape = document.querySelector('body > .market-tape');
      if (tape && bar.parentNode) bar.parentNode.insertBefore(tape, bar.nextSibling);
      moved = true;
    }
    root.classList.add('has-dock');
    return true;
  }

  function measure() {
    var bar = document.querySelector('.workspace-bar');
    var h = root.classList.contains('has-dock') && bar ? bar.getBoundingClientRect().height : 0;
    root.style.setProperty('--dock-h', Math.round(h) + 'px');
  }

  // ── glide tabs ──
  var bars = [];
  function activeIn(scroller) {
    return scroller.querySelector('.ptabs__btn.is-on, a.is-on, a[aria-current="page"], a[aria-current="true"]');
  }
  function place(scroller, instant) {
    var lens = scroller.querySelector(':scope > .glide-lens');
    var act = activeIn(scroller);
    if (!lens) return;
    if (!act || !mq.matches) { lens.style.width = '0px'; return; }
    if (instant) lens.classList.add('is-instant');
    lens.style.width = act.offsetWidth + 'px';
    lens.style.transform = 'translateX(' + act.offsetLeft + 'px)';
    if (instant) { void lens.offsetWidth; lens.classList.remove('is-instant'); }
    fades(scroller);
  }
  function fades(scroller) {
    var max = scroller.scrollWidth - scroller.clientWidth;
    scroller.classList.toggle('glide-fade-l', scroller.scrollLeft > 4);
    scroller.classList.toggle('glide-fade-r', max - scroller.scrollLeft > 4);
  }
  function glide(scroller) {
    if (!scroller || scroller.__glide) return;
    scroller.__glide = true;
    var lens = document.createElement('span');
    lens.className = 'glide-lens';
    lens.setAttribute('aria-hidden', 'true');
    scroller.insertBefore(lens, scroller.firstChild);
    bars.push(scroller);
    scroller.addEventListener('scroll', function () { fades(scroller); }, { passive: true });
    scroller.addEventListener('click', function (e) {
      var t = e.target.closest('a, .ptabs__btn');
      if (!t || !scroller.contains(t)) return;
      // Links navigate: glide there first so the tap feels instant.
      if (t.tagName === 'A') {
        lens.style.width = t.offsetWidth + 'px';
        lens.style.transform = 'translateX(' + t.offsetLeft + 'px)';
      }
    });
    if (window.MutationObserver) {
      new MutationObserver(function () { place(scroller, false); })
        .observe(scroller, { subtree: true, attributes: true, attributeFilter: ['class', 'aria-current'] });
    }
    var act = activeIn(scroller);
    if (act && scroller.scrollWidth > scroller.clientWidth) {
      scroller.scrollLeft = Math.max(0, act.offsetLeft - (scroller.clientWidth - act.offsetWidth) / 2);
    }
    place(scroller, true);
  }
  function scan() {
    document.querySelectorAll('.ptabs__in, .main-content .wa-nav, .main-content .apex-tabs').forEach(glide);
    bars.forEach(function (s) { place(s, true); });
  }

  function apply() {
    if (mq.matches) dock(); else root.classList.remove('has-dock');
    measure();
    scan();
  }
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', apply); else apply();
  window.addEventListener('load', function () { measure(); scan(); });
  window.addEventListener('resize', function () { measure(); bars.forEach(function (s) { place(s, true); }); });
  if (mq.addEventListener) mq.addEventListener('change', apply);
  // phone_tabs.js builds its bar after load on some pages.
  document.addEventListener('ptab:change', function () { scan(); });
})();
