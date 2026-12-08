/* Tradestaar Link client: talks to the small helper on the trader's Mac
   (127.0.0.1:47821) that puts a ticker into Webull Desktop's search box.
   Symbol linking only: the helper never places or changes orders. */
(function () {
  'use strict';
  if (window.WebullLink) return;
  var BASE = 'http://127.0.0.1:47821';
  var AUTO_KEY = 'tsl_auto_v1';

  function call(path, opts, ms) {
    var ctl = window.AbortController ? new AbortController() : null;
    var t = ctl ? setTimeout(function () { ctl.abort(); }, ms) : null;
    var o = Object.assign({mode: 'cors', cache: 'no-store'}, opts || {});
    if (ctl) o.signal = ctl.signal;
    return fetch(BASE + path, o)
      .then(function (r) { return r.json().catch(function () { return {ok: false, message: 'Unexpected reply from Tradestaar Link.'}; }); })
      .catch(function () {
        return {ok: false, error: 'offline',
          message: 'Tradestaar Link isn’t reachable on this computer. Set it up from Radar → Webull link.'};
      })
      .finally(function () { if (t) clearTimeout(t); });
  }
  function post(path, body, ms) {
    return call(path, {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body || {})}, ms);
  }

  window.WebullLink = {
    status: function () { return call('/ping', {}, 1500); },
    send: function (sym) { return post('/symbol', {symbol: String(sym || '').toUpperCase()}, 9000); },
    calibrate: function (wait) { return post('/calibrate', {wait: wait || 4}, 20000); },
    auto: function () { try { return localStorage.getItem(AUTO_KEY) === '1'; } catch (e) { return false; } },
    setAuto: function (on) { try { localStorage.setItem(AUTO_KEY, on ? '1' : '0'); } catch (e) { /* storage blocked */ } }
  };
})();
