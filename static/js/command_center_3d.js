/* =================================================================
   Tradestaar Elite — 2027 Command Center 3D layer
   -----------------------------------------------------------------
   Three pieces, all presentation only, no dependencies, no network of
   their own:

   1. Backdrop  — a fixed perspective grid + particle field behind the app.
   2. Market globe — on any page with [data-cc3d-orb]. Every node is a real
      symbol from the market tape; colour = direction, spike = size of the
      move. It reads the tape the server rendered, then listens for the
      tape's own 45s poll (event "tradestaar:tape"), so it never makes an
      extra quote request and never shows a number the tape did not have.
   3. Tilt — a light 3D tilt on cards under a fine pointer.

   Honours prefers-reduced-motion (one still frame, no tilt) and pauses
   whenever the tab is hidden.
   ================================================================= */
(function () {
  'use strict';

  // Company symbols for the ticker tags on the globe (same source as the
  // market tape and ticker_logos.js). Loaded once per ticker; a ticker with
  // no logo just keeps its text tag. The images are only drawn, never read
  // back, so the tag canvas never needs their pixels.
  var LOGO_OK = /^[A-Z]{1,5}([.\-][A-Z]{1,2})?$/, LOGO_SKIP = { ES: 1, NQ: 1, YM: 1, RTY: 1, VIX: 1, CL: 1, GC: 1, DXY: 1, BTC: 1, ETH: 1 };
  var LOGOS = {}, logoBad = {};
  try { logoBad = JSON.parse(sessionStorage.getItem('tkLogoBad') || '{}') || {}; } catch (e) { logoBad = {}; }
  function logoFor(sym) {
    if (!sym || !LOGO_OK.test(sym) || LOGO_SKIP[sym] || logoBad[sym]) return null;
    var im = LOGOS[sym];
    if (im === undefined) {
      im = LOGOS[sym] = new Image(); im.decoding = 'async';
      im.onerror = function () {
        if (!im._fb) { im._fb = 1; im.src = 'https://financialmodelingprep.com/image-stock/' + encodeURIComponent(sym) + '.png'; return; }
        LOGOS[sym] = null; logoBad[sym] = 1;
        try { sessionStorage.setItem('tkLogoBad', JSON.stringify(logoBad)); } catch (e) {}
      };
      im.src = 'https://assets.parqet.com/logos/symbol/' + encodeURIComponent(sym) + '?format=png';
      return null;
    }
    return im && im.complete && im.naturalWidth > 4 ? im : null;
  }
  function drawLogo(ctx, im, x, y, size, alpha) {
    var r = im.naturalWidth / im.naturalHeight, w = size, h = size;
    if (r > 1) h = size / r; else w = size * r;
    ctx.save(); ctx.globalAlpha = alpha;
    ctx.shadowColor = 'rgba(220,235,255,0.55)'; ctx.shadowBlur = 2;
    ctx.drawImage(im, x + (size - w) / 2, y + (size - h) / 2, w, h);
    ctx.restore();
  }

  var reduceMotion = window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches;
  var finePointer = window.matchMedia && window.matchMedia('(hover: hover) and (pointer: fine)').matches;
  var DPR = Math.min(window.devicePixelRatio || 1, 1.5);

  function cssVar(name, fallback) {
    var v = getComputedStyle(document.documentElement).getPropertyValue(name);
    return (v && v.trim()) || fallback;
  }
  function hexToRgb(hex) {
    var m = /^#?([0-9a-f]{2})([0-9a-f]{2})([0-9a-f]{2})$/i.exec((hex || '').trim());
    return m ? [parseInt(m[1], 16), parseInt(m[2], 16), parseInt(m[3], 16)] : null;
  }
  function rgba(rgb, a) { return 'rgba(' + rgb[0] + ',' + rgb[1] + ',' + rgb[2] + ',' + a + ')'; }

  var CYAN = [79, 227, 255];
  // The page accent (each section of the app has its own colour).
  var GOLD = (function () {
    var v = cssVar('--cc-accent-rgb', '241, 199, 91').split(',').map(function (x) { return parseInt(x, 10); });
    return v.length === 3 && v.every(isFinite) ? v : [241, 199, 91];
  })();
  var VIOLET = [139, 124, 255];
  var ALERT_GOLD = [245, 196, 81];   // price-alert shockwaves: always gold
  var POS = hexToRgb(cssVar('--pos-500', '#22C58B')) || [34, 197, 139];
  var NEG = hexToRgb(cssVar('--neg-500', '#FF4D45')) || [255, 77, 69];
  var FLAT = [174, 183, 194];

  // Shared pointer for parallax
  var pointer = { x: 0, y: 0, tx: 0, ty: 0 };
  window.addEventListener('pointermove', function (e) {
    pointer.tx = (e.clientX / window.innerWidth) * 2 - 1;
    pointer.ty = (e.clientY / window.innerHeight) * 2 - 1;
  }, { passive: true });

  // One clock for everything, ~40fps cap, paused when hidden.
  var tasks = [];
  var last = 0;
  function loop(t) {
    if (!document.hidden) {
      if (t - last > 24) {
        var dt = Math.min((t - last) / 1000, 0.05);
        last = t;
        pointer.x += (pointer.tx - pointer.x) * 0.05;
        pointer.y += (pointer.ty - pointer.y) * 0.05;
        for (var i = 0; i < tasks.length; i++) tasks[i](t / 1000, dt);
      }
    }
    if (!reduceMotion) requestAnimationFrame(loop);
  }

  function fitCanvas(canvas, w, h) {
    var cw = Math.round(w * DPR), ch = Math.round(h * DPR);
    if (canvas.width !== cw || canvas.height !== ch) { canvas.width = cw; canvas.height = ch; }
    var ctx = canvas.getContext('2d');
    ctx.setTransform(DPR, 0, 0, DPR, 0, 0);
    return ctx;
  }

  /* ───────────────────────── 1. Backdrop ───────────────────────── */
  function initBackdrop() {
    var canvas = document.getElementById('cc3d-backdrop');
    if (!canvas || !canvas.getContext) return;
    var W = 0, H = 0, ctx;
    var small = window.innerWidth < 640;
    var N = small ? 60 : 140;
    var pts = [];
    for (var i = 0; i < N; i++) {
      pts.push({ x: (Math.random() * 2 - 1) * 1600, y: (Math.random() * 2 - 1) * 900, z: Math.random() * 2000 + 100, c: Math.random() < 0.18 ? GOLD : (Math.random() < 0.3 ? VIOLET : CYAN) });
    }
    function resize() { W = window.innerWidth; H = window.innerHeight; ctx = fitCanvas(canvas, W, H); }
    window.addEventListener('resize', resize, { passive: true });
    resize();

    var gridOffset = 0;
    function draw(time, dt) {
      ctx.clearRect(0, 0, W, H);
      var f = Math.min(W, H) * 0.9;            // focal length
      var cx = W / 2 - pointer.x * 30;
      var cy = H * 0.42 - pointer.y * 20;
      var horizon = H * 0.66 - pointer.y * 12;
      // Pages with a painted scene (the Command Center) keep only the particles.
      if (!document.documentElement.classList.contains('cc-scene')) {
      var aur = ctx.createRadialGradient(cx, horizon, 10, cx, horizon, Math.max(W, H) * 0.55);
       aur.addColorStop(0, rgba(CYAN, 0.28));
aur.addColorStop(0.35, rgba(POS, 0.16));
aur.addColorStop(0.7, rgba(CYAN, 0.05));
aur.addColorStop(1, 'rgba(0,0,0,0)');
ctx.fillStyle = aur;
ctx.fillRect(0, horizon - H * 0.42, W, H * 0.56);
var hBand = ctx.createLinearGradient(0, horizon - 22, 0, horizon + 18);
hBand.addColorStop(0, 'rgba(0,0,0,0)');
hBand.addColorStop(0.5, rgba(CYAN, 0.34));
hBand.addColorStop(1, 'rgba(0,0,0,0)');
ctx.fillStyle = hBand;
ctx.fillRect(0, horizon - 22, W, 40);
       // Glowing 3D neon mountain ridges on left and right horizon
var ridgePeaks = [[0, 0.24], [0.07, 0.74], [0.15, 0.46], [0.23, 0.95], [0.31, 0.54], [0.39, 0.28], [0.46, 0.0]];
for (var layer = 0; layer < 2; layer++) {
var maxH = H * (layer === 0 ? 0.17 : 0.115);
var pxShift = -pointer.x * (layer === 0 ? 14 : 26);
var baseY = horizon - pointer.y * (layer === 0 ? 4 : 8);
var mCol = layer === 0 ? CYAN : POS;
for (var side = -1; side <= 1; side += 2) {
var ptsM = [];
for (var k = 0; k < ridgePeaks.length; k++) {
var xf = ridgePeaks[k][0] * (layer === 0 ? 1 : 0.92);
var hf = ridgePeaks[k][1] * (0.85 + 0.15 * Math.sin(k * 2.1 + layer + side));
var mx = (side < 0 ? W * xf : W * (1 - xf)) + pxShift;
var my = baseY - maxH * hf;
ptsM.push([mx, my]);
}
ctx.beginPath();
ctx.moveTo(side < 0 ? -20 : W + 20, baseY);
for (var k = 0; k < ptsM.length; k++) ctx.lineTo(ptsM[k][0], ptsM[k][1]);
ctx.lineTo(ptsM[ptsM.length - 1][0], baseY);
ctx.closePath();
ctx.fillStyle = 'rgba(4, 10, 22, 0.84)';
ctx.fill();
ctx.save();
ctx.beginPath();
for (var k = 0; k < ptsM.length; k++) {
if (k === 0) ctx.moveTo(ptsM[k][0], ptsM[k][1]);
else ctx.lineTo(ptsM[k][0], ptsM[k][1]);
}
ctx.shadowColor = rgba(mCol, 0.9);
ctx.shadowBlur = layer === 0 ? 14 : 18;
ctx.strokeStyle = rgba(mCol, layer === 0 ? 0.72 : 0.92);
ctx.lineWidth = layer === 0 ? 1.4 : 1.8;
ctx.stroke();
ctx.shadowBlur = 0;
ctx.strokeStyle = rgba(mCol, 0.24);
ctx.lineWidth = 0.8;
ctx.beginPath();
for (var k = 1; k < ptsM.length - 1; k++) {
ctx.moveTo(ptsM[k][0], ptsM[k][1]);
ctx.lineTo(ptsM[k][0] + side * 24, baseY);
}
ctx.stroke();
ctx.restore();
}
}
       
      // Perspective floor grid
      gridOffset = (gridOffset + dt * 60) % 80;
      var camH = 160;
      ctx.lineWidth = 1;
      for (var z = 80 - gridOffset; z < 2600; z += 80) {
        var y = horizon + (camH * f) / (z + 1) * 0.35;
        if (y > H + 2) continue;
        var a = Math.max(0, 0.16 - z / 2600 * 0.16);
        ctx.strokeStyle = rgba(Math.round((z + gridOffset) / 80) % 2 === 0 ? CYAN : POS, a * 1.35);
        ctx.beginPath(); ctx.moveTo(0, y); ctx.lineTo(W, y); ctx.stroke();
      }
      var vg = ctx.createLinearGradient(0, horizon, 0, H);
      vg.addColorStop(0, rgba(CYAN, 0));
      vg.addColorStop(1, rgba(CYAN, 0.13));
var vg2 = ctx.createLinearGradient(0, horizon, 0, H);
vg2.addColorStop(0, rgba(POS, 0));
vg2.addColorStop(1, rgba(POS, 0.16));

      ctx.strokeStyle = vg;
      for (var gx = -12; gx <= 12; gx++) {
ctx.strokeStyle = (gx % 2 === 0) ? vg : vg2;
        var spread = gx * W * 0.16;
        ctx.beginPath(); ctx.moveTo(cx + spread * 0.04, horizon); ctx.lineTo(cx + spread, H + 40); ctx.stroke();
      }
      // Horizon glow
      var hg = ctx.createLinearGradient(0, horizon - 60, 0, horizon + 30);
      hg.addColorStop(0, rgba(CYAN, 0));
      hg.addColorStop(0.7, rgba(CYAN, 0.07));
      hg.addColorStop(1, rgba(GOLD, 0));
      ctx.fillStyle = hg;
      ctx.fillRect(0, horizon - 60, W, 90);

      }
      // Particle field drifting toward the camera, with near-neighbour links
      var proj = [];
      for (var i = 0; i < pts.length; i++) {
        var p = pts[i];
        p.z -= dt * 90;
        if (p.z < 60) { p.z = 2100; p.x = (Math.random() * 2 - 1) * 1600; p.y = (Math.random() * 2 - 1) * 900; }
        var s = f / p.z;
        var px = cx + (p.x - pointer.x * 120) * s;
        var py = cy + (p.y - pointer.y * 80) * s;
        if (px < -20 || px > W + 20 || py < -20 || py > H + 20) continue;
        var alpha = Math.min(1, (2100 - p.z) / 900) * 0.75;
        proj.push([px, py, s, alpha, p.c]);
      }
      if (!small) {
        ctx.lineWidth = 0.6;
        for (var a1 = 0; a1 < proj.length; a1++) {
          for (var b1 = a1 + 1; b1 < proj.length; b1++) {
            var dx = proj[a1][0] - proj[b1][0], dy = proj[a1][1] - proj[b1][1];
            var d2 = dx * dx + dy * dy;
            if (d2 < 9000) {
              ctx.strokeStyle = rgba(CYAN, (1 - d2 / 9000) * 0.12 * Math.min(proj[a1][3], proj[b1][3]));
              ctx.beginPath(); ctx.moveTo(proj[a1][0], proj[a1][1]); ctx.lineTo(proj[b1][0], proj[b1][1]); ctx.stroke();
            }
          }
        }
      }
      for (var k = 0; k < proj.length; k++) {
        var q = proj[k];
        var r = Math.max(0.6, q[2] * 2.2);
        ctx.fillStyle = rgba(q[4], q[3]);
        ctx.beginPath(); ctx.arc(q[0], q[1], r, 0, 6.2832); ctx.fill();
      }
    }
    tasks.push(draw);
    draw(0, 0);
  }

  /* ─────────────────────── 2. Market globe ─────────────────────── */
  function readTapeFromDom() {
    var seen = {}, items = [];
    document.querySelectorAll('.market-tape [data-mtape]').forEach(function (el) {
      var sym = el.getAttribute('data-mtape');
      if (!sym || seen[sym]) return;
      seen[sym] = 1;
      var pxEl = el.querySelector('[data-mtape-px]');
      var chEl = el.querySelector('[data-mtape-chg]');
      var px = pxEl ? parseFloat(pxEl.textContent) : NaN;
      var ch = chEl ? parseFloat((chEl.textContent || '').replace('%', '')) : NaN;
      items.push({ symbol: sym, sector: el.getAttribute('data-mtape-sector'), price: isFinite(px) ? px : null, change_pct: isFinite(ch) ? ch : null });
    });
    return items;
  }

  function initOrb(host) {
    var canvas = host.querySelector('canvas');
    if (!canvas || !canvas.getContext) return;
    var hud = host.querySelector('[data-cc3d-hud]');
    var decor = host.getAttribute('data-cc3d-orb') === 'decor';
    var ctx, W = 0, H = 0;
    var nodes = [];
    var lastSync = 0;
    var rotY = -0.35, rotX = -0.3, velY = reduceMotion ? 0 : 0.1, dragging = false, lx = 0, ly = 0;

    function resize() {
      var r = host.getBoundingClientRect();
      W = Math.max(200, r.width); H = Math.max(200, r.height);
      ctx = fitCanvas(canvas, W, H);
    }
    if (window.ResizeObserver) new ResizeObserver(resize).observe(host);
    else window.addEventListener('resize', resize, { passive: true });
    resize();

    /* ── Real Earth texture ───────────────────────────────────────────
       /static/img/earth.webp is an equirectangular map built from Natural
       Earth coastlines (top half) and city lights from real city
       populations (bottom half); scripts/build_earth_texture.py makes it.
       Each frame every pixel of the disc is ray-cast through the same
       perspective as project(), rotated back to lat/lon and shaded. */
    var EARTH_SIL = Math.sqrt(10.24 * 4 / 36.96);   // silhouette radius / R for persp 3.2

    // World point for a latitude/longitude, in the same frame as project()
    // and the texture (east is +lon).
    function geo(lat, lon) {
      var a = lat * 0.0174533, o = lon * 0.0174533;
      return [Math.cos(a) * Math.cos(o), -Math.sin(a), -Math.cos(a) * Math.sin(o)];
    }
    function toCam(v) {
      var cY = Math.cos(rotY), sY = Math.sin(rotY), cX = Math.cos(rotX), sX = Math.sin(rotX);
      var x1 = v[0] * cY + v[2] * sY, z1 = -v[0] * sY + v[2] * cY;
      return [x1, v[1] * cX - z1 * sX, v[1] * sX + z1 * cX];
    }
    // Where the sun is overhead right now (declination + hour angle), so the
    // lit half of the globe is the real day side.
    function subsolar(now) {
      var start = Date.UTC(now.getUTCFullYear(), 0, 0), day = (now - start) / 864e5;
      var decl = -23.44 * Math.cos(2 * Math.PI / 365 * (day + 10));
      var hrs = now.getUTCHours() + now.getUTCMinutes() / 60;
      return [decl, -15 * (hrs - 12)];
    }
    var sunCam = [-0.52, -0.42, 0.74], lastSunSent = 0;

    /* Sector continents: each sector owns a landmass, pins cluster inside it. */
    var REGIONS = {
      TECH:    { code: 'XLK',  alat: 38,  alon: -102 },
      FIN:     { code: 'XLF',  alat: 48,  alon: 8 },
      INDUS:   { code: 'XLI',  alat: 55,  alon: 96 },
      STAPLES: { code: 'XLP',  alat: -22, alon: -104 },
      CONS:    { code: 'XLY',  alat: -16, alon: -58 },
      COMM:    { code: 'XLC',  alat: 20,  alon: 80 },
      HEALTH:  { code: 'XLV',  alat: -4,  alon: 22 },
      ENERGY:  { code: 'XLE',  alat: 24,  alon: 48 },
      MAT:     { code: 'XLB',  alat: -29, alon: 145 },
      UTIL:    { code: 'XLU',  alat: 30,  alon: 128 },
      REAL:    { code: 'XLRE', alat: -28, alon: 76 },
      INDEX:   { code: 'INDEX', alat: 58, alon: -45 },
      FUT:     { code: 'FUT',  alat: 4,   alon: -25 },
      OTHER:   { code: '',     alat: 10,  alon: -157 }
    };
    var SECTOR_NAMES = {};
    try { SECTOR_NAMES = JSON.parse(host.getAttribute('data-sector-names') || '{}') || {}; } catch (e) {}
    var ETF_REGION = Object.create(null);
    Object.keys(REGIONS).forEach(function (key) {
      var region = REGIONS[key];
      ETF_REGION[region.code] = key;
      region.name = SECTOR_NAMES[region.code] || 'Pending classification';
      region.lat = region.alat;
      region.lon = region.alon;
      region.spread = 6;
    });
    var SECTORS = {};
    try { SECTORS = JSON.parse(host.getAttribute('data-sectors') || '{}') || {}; } catch (e) { SECTORS = {}; }
    var useRegions = !!host.getAttribute('data-sectors');
    // The scanner's 7-check swing score (1–10) per ticker, from its last scan.
    var SCORES = {};
    try { SCORES = JSON.parse(host.getAttribute('data-scores') || '{}') || {}; } catch (e) { SCORES = {}; }
    function regionFor(symbol, sector) {
      symbol = String(symbol || '').toUpperCase();
      var code = sector || SECTORS[symbol];
      if (ETF_REGION[code]) return ETF_REGION[code];
      if (symbol.startsWith('^')) return 'INDEX';
      if (symbol.endsWith('=F') || symbol.endsWith('=X')) return 'FUT';
      return 'OTHER';
    }
    // Starred tickers (the orbit) always get a name tag on the globe.
    var starred = {}, chipSet = {}, chipRects = [];
    // Zoom + sector focus state.
    var zoom = 1, zoomTo = 1, ZMIN = 1, ZMAX = 3.6, focusKey = null, sectorHits = [], lastHidden = {}, zoomSent = 1;
    var shiftX = 0, shiftTo = 0;   // slide the globe right while the sector panel is open
    document.addEventListener('cmd27:sector', function (e) {
      var on = !!e.detail;
      // Measure after the panel is laid out: slide only by what it covers.
      requestAnimationFrame(function () {
        var panel = document.getElementById('cmd27-sector');
        if (!on || !panel || panel.hidden || W <= 520) { shiftTo = 0; return; }
        var pr = panel.getBoundingClientRect(), hr = canvas.getBoundingClientRect();
        var cover = Math.max(0, pr.right - hr.left);
        shiftTo = Math.min(cover * 0.5, W * 0.22);
      });
    });
    function clampZ(z) { return Math.max(ZMIN, Math.min(ZMAX, z)); }
    document.addEventListener('cmd27:zoom-cmd', function (e) {
      var d = e.detail && e.detail.dir;
      if (d === 'explore') zoomTo = 1.65;
      else if (d === 'in') zoomTo = clampZ(zoomTo * 1.45);
      else if (d === 'out') { zoomTo = clampZ(zoomTo / 1.45); if (zoomTo <= (memberMode ? 1.15 : 1.05)) { zoomTo = 1; clearFocus(); } }
      else if (d === 'reset') { zoomTo = 1; flyTo = null; clearFocus(); closeCard(); }
      if (reduceMotion) requestAnimationFrame(function () { draw(0, 0); });
    });
    document.addEventListener('cmd27:sector-close', function () { clearFocus(); zoomTo = 1; });
    function clearFocus() {
      if (!focusKey) return;
      focusKey = null;
      document.dispatchEvent(new CustomEvent('cmd27:sector', { detail: null }));
    }
    // Spin + tilt (+ optional zoom) so a world point faces you.
    function flyToVec(v, z, done) {
      var tY = Math.atan2(-v[0], v[2]), z1 = Math.sqrt(v[0] * v[0] + v[2] * v[2]);
      var tX = Math.max(-1.1, Math.min(1.1, Math.atan2(v[1], z1)));
      var dY = Math.atan2(Math.sin(tY - rotY), Math.cos(tY - rotY));
      flyTo = { fromY: rotY, toY: rotY + dY, fromX: rotX, toX: tX, t: 0, done: done || null };
      if (z) zoomTo = clampZ(z);
      velY = 0;
      if (reduceMotion) requestAnimationFrame(function () { draw(0, 0); });
    }
    var focusT0 = 0;
    function focusRegion(k) {
      var rg = REGIONS[k]; if (!rg) return;
      if (etfMode && !replayMode && !memberMode && nodeFor(rg.code)) {
        exploreFund(rg.code);
        return;
      }
      if (focusKey !== k) {
        focusT0 = performance.now() / 1000;
        // Pins rise biggest movers first.
        nodes.filter(function (nd) { return nd.region === k; })
          .sort(function (a, b) { return Math.abs(b.chg || 0) - Math.abs(a.chg || 0); })
          .forEach(function (nd, i) { nd.rise = i; });
      }
      focusKey = k;
      var z = Math.max(1.7, Math.min(3.2, 26 / (rg.eff || rg.spread) + 0.9));
      flyToVec(geo(rg.lat, rg.lon), z);
      sendSector(k);
    }
    // The panel's rows/average — re-sent on every tape update without moving the camera.
    function sendSector(k) {
      var rg = REGIONS[k]; if (!rg) return;
      var rows = nodes.filter(function (nd) { return nd.region === k; })
        .map(function (nd) { return { symbol: nd.symbol, chg: nd.chg, price: nd.price, session: nd.session }; })
        .sort(function (a, b) { return (b.chg == null ? -1e9 : b.chg) - (a.chg == null ? -1e9 : a.chg); });
      var known = rows.filter(function (r) { return r.chg != null && !/VIX/.test(r.symbol); });
      var avg = known.length ? known.reduce(function (t, r) { return t + Number(r.chg); }, 0) / known.length : null;
      var nx = rows.filter(function (r) { return r.session; }).length;
      document.dispatchEvent(new CustomEvent('cmd27:sector', { detail: { key: k, code: rg.code || 'pending', name: rg.name, avg: avg, rows: rows, ext: nx, portfolio: pMode } }));
    }
    document.addEventListener('cmd27:sector-open', function (e) {
      var d = e.detail;
      if (d && memberMode && ETF_REGION[d.code] && /^XL/.test(d.code)) { exploreFund(d.code); return; }
      if (d) focusRegion(d.key || (d.code === 'pending' ? 'OTHER' : ETF_REGION[d.code]));
    });
    // Clear space between the side panels (wide screens), from the page.
    var safeHalf = null;
    var ctlRects = [];
    document.addEventListener('cmd27:safe', function (e) {
      safeHalf = (e.detail && e.detail.half) || null;
      ctlRects = (e.detail && e.detail.obst) || [];
    });
    // My Portfolio view: pins become your holdings (sized by $ value).
    var pMode = false, etfMode = false, memberMode = false, replayMode = false, lastTape = null;
    function exploreFund(symbol) {
      document.dispatchEvent(new CustomEvent('cmd27:explore', {detail: {symbol: symbol}}));
    }
    document.addEventListener('cmd27:mode', function (e) {
      clearFocus(); closeCard(); zoomTo = 1; flyTo = null;
      if (e.detail.mode === 'portfolio') {
        etfMode = memberMode = replayMode = false;
        if (!pMode) setData([]);
        else setData(lastSet);
      }
      if (reduceMotion) requestAnimationFrame(function () { draw(0, 0); });
    });
    document.addEventListener('cmd27:etf-data', function (e) {
      var data = e.detail;
      etfMode = !data.tape;
      memberMode = !!data.members;
      replayMode = !!data.replay;
      if (replayMode && exOpen) closeExch();
      if (data.center) clearFocus();
      setData(data.tape ? lastTape || readTapeFromDom() : data.items);
      if (data.center && nodes.length) {
        var first = nodes[0];
        flyToVec([first.x, first.y, first.z]);
      }
    });
    document.addEventListener('cmd27:portfolio', function (e) {
      var it = e.detail && e.detail.items;
      if (it && it.length) {
        pMode = true;
        setData(it);
      } else if (pMode) {
        pMode = false;
        setData(lastTape || readTapeFromDom());
      }
    });
    // Shockwaves (alert hit / buy zone) and earnings this week.
    var flagged = {}, waves = [], EARN = {};
    try {
      JSON.parse(host.getAttribute('data-earnings') || '[]').forEach(function (ev) {
        var su = String(ev.s || '').toUpperCase(); if (su && (!EARN[su] || ev.d < EARN[su].d)) EARN[su] = ev;
      });
    } catch (e) { EARN = {}; }
    function earnDays(sym) {
      var ev = EARN[sym]; if (!ev) return null;
      var m = /^(\d{4})-(\d{2})-(\d{2})/.exec(String(ev.d || '')); if (!m) return null;
      var et; try { et = new Date().toLocaleDateString('en-CA', { timeZone: 'America/New_York' }); } catch (e2) { et = new Date().toISOString().slice(0, 10); }
      var d = Math.round((Date.UTC(+m[1], +m[2] - 1, +m[3]) - Date.UTC(+et.slice(0, 4), +et.slice(5, 7) - 1, +et.slice(8, 10))) / 864e5);
      return d >= 0 && d <= 7 ? d : null;
    }
    document.addEventListener('cmd27:flags', function (e) {
      var d = e.detail || {}; flagged = {};
      Object.keys(d.zone || {}).forEach(function (k) { flagged[k] = 'zone'; });
      Object.keys(d.alert || {}).forEach(function (k) { flagged[k] = 'alert'; });
      var t0 = performance.now() / 1000;
      (d.fresh || []).forEach(function (f, i) { waves.push({ symbol: String(f.symbol).toUpperCase(), kind: f.kind, t0: t0 + i * 0.35 }); });
      var lg = document.getElementById('cmd27-legend');
      if (lg) lg.classList.toggle('has-wave', Object.keys(flagged).length > 0);
    });
    (function () {
      var lg = document.getElementById('cmd27-legend');
      if (lg) lg.classList.toggle('has-earn', Object.keys(EARN).some(function (k) { return earnDays(k) != null; }));
    })();
    document.addEventListener('cmd27:chips', function (e) {
      chipSet = {}; ((e.detail && e.detail.tickers) || []).forEach(function (t) { chipSet[String(t).toUpperCase()] = 1; });
      chipRects = (e.detail && e.detail.rects) || [];
      // The reduced-motion frame can precede the DOM chip measurements.
      if (reduceMotion && ctx && !decor) requestAnimationFrame(function () { draw(0, 0); });
    });
    document.addEventListener('cmd27:orbit', function (e) {
      starred = {}; ((e.detail && e.detail.tickers) || []).forEach(function (t) { starred[String(t).toUpperCase()] = 1; });
      if (typeof selected !== 'undefined' && selected && typeof renderCard === 'function') renderCard();
    });
    /* Sector layout. Every sector gets its own territory, sized to how many
       pins it holds, and pins sit on one even grid over the whole globe
       (a Fibonacci lattice), so no two pins are ever closer than the grid
       step (~8°). Sectors grow as compact clusters around home points.
       Territories grow from fixed home points in turn — the sector that is
       furthest behind its share claims the next-nearest free grid point — so
       big sectors get big land and small ones keep a spot of their own. */
    function lattice(M) {
      var pts = [], golden = Math.PI * (3 - Math.sqrt(5)), N = Math.ceil(M / 0.917);
      for (var i = 0; i < N; i++) {
        var y = 1 - (i + 0.5) / N * 2, lat = Math.asin(y) * 57.29578;
        if (lat > 72 || lat < -62) continue;          // keep off the squashed poles
        var lon = ((i * golden * 57.29578) % 360 + 540) % 360 - 180;
        pts.push(geo(lat, lon));
      }
      return pts;
    }
    function dot3(a, b) { return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]; }
    var layoutKey = '', layoutPos = null, layoutStep = 14;
    function placeInRegions(list) {
      var groups = {};
      list.forEach(function (t) { var k = regionFor(t.symbol, t.sector); (groups[k] = groups[k] || []).push(t); });
      var keys = Object.keys(groups).sort();
      // Same pins in the same sectors → same layout (pins don't jump on every quote).
      var key = keys.map(function (k) { return k + ':' + groups[k].map(function (t) { return t.symbol; }).sort().join(','); }).join('|') + (pMode ? '|p' : '');
      if (key === layoutKey && layoutPos) return layoutPos;
      // Grid step ≈ 8°: sectors stay compact clusters on their own continent
      // with ocean between them, yet no two pins are closer than one step.
      var total = list.length, M = Math.max(Math.ceil(37800 / (8 * 8)), Math.ceil(total * 2.4));
      var pts = lattice(M), taken = new Uint8Array(pts.length);
      var step = Math.sqrt(37800 / pts.length);       // grid spacing in degrees
      layoutStep = step;
      // Neighbours on the grid; a point next to one sector is kept free for
      // the others, which leaves a dark channel between territories.
      var nb = pts.map(function () { return []; }), cosN = Math.cos(step * 1.35 * 0.0174533);
      for (var a1 = 0; a1 < pts.length; a1++) for (var b1 = a1 + 1; b1 < pts.length; b1++)
        if (dot3(pts[a1], pts[b1]) > cosN) { nb[a1].push(b1); nb[b1].push(a1); }
      var owner = new Int16Array(pts.length).fill(-1);
      var S = keys.map(function (k, si) {
        var rg = REGIONS[k];
        return { k: k, i: si, need: groups[k].length, got: [], a: geo(rg.alat, rg.alon) };
      });
      // Region growing: a sector only takes free points touching its own land,
      // nearest its home first, and never one touching another sector (that
      // keeps a dark channel between territories). Boxed in → it may touch;
      // fully enclosed → it starts a new patch at the nearest free point.
      function pick(sec, level) {
        var best = -1, bs = -9;
        for (var p2 = 0; p2 < pts.length; p2++) {
          if (owner[p2] !== -1) continue;
          var own = false, other = false, ns = nb[p2];
          for (var q = 0; q < ns.length; q++) { var o = owner[ns[q]]; if (o === sec.i) own = true; else if (o !== -1) other = true; }
          if (level < 2 && sec.got.length && !own) continue;
          if (level < 1 && other) continue;
          var sc = dot3(pts[p2], sec.a);
          if (sc > bs) { bs = sc; best = p2; }
        }
        return best;
      }
      for (;;) {
        var next = null;
        S.forEach(function (sec) { if (sec.got.length < sec.need && (!next || sec.got.length / sec.need < next.got.length / next.need)) next = sec; });
        if (!next) break;
        var pi = pick(next, 0); if (pi < 0) pi = pick(next, 1); if (pi < 0) pi = pick(next, 2);
        if (pi < 0) { next.need = next.got.length; continue; }   // globe full (never with 2.4× points)
        owner[pi] = next.i; taken[pi] = 1; next.got.push(pi);
      }
      var pos = {};
      S.forEach(function (sec) {
        // Portfolio: biggest holding at the heart. Market: alphabetical (stable).
        var g = groups[sec.k].slice().sort(pMode
          ? function (a, b) { return (b.weight || 0) - (a.weight || 0); }
          : function (a, b) { return a.symbol < b.symbol ? -1 : 1; });
        var c = [0, 0, 0];
        sec.got.forEach(function (pi) { c[0] += pts[pi][0]; c[1] += pts[pi][1]; c[2] += pts[pi][2]; });
        var cl = Math.sqrt(c[0] * c[0] + c[1] * c[1] + c[2] * c[2]) || 1; c = [c[0] / cl, c[1] / cl, c[2] / cl];
        var dists = sec.got.map(function (pi) { return Math.acos(Math.max(-1, Math.min(1, dot3(pts[pi], c)))) * 57.29578; }).sort(function (a, b) { return a - b; });
        var rg = REGIONS[sec.k];
        rg.lat = -Math.asin(c[1]) * 57.29578;
        rg.lon = Math.atan2(-c[2], c[0]) * 57.29578;
        // Border hugs the territory: 90th-percentile reach + a little margin.
        rg.eff = Math.max(3, dists[Math.min(dists.length - 1, Math.floor(dists.length * 0.9))] + step * 0.4 - 3);
        // Heart of the territory first.
        var byC = sec.got.slice().sort(function (i, j) { return dot3(pts[j], c) - dot3(pts[i], c); });
        g.forEach(function (t, i) { pos[t.symbol] = { v: pts[byC[i]], region: sec.k, rank: i }; });
      });
      layoutKey = key; layoutPos = pos;
      return pos;
    }
    /* Exchanges: a beacon pulses green while the exchange is inside its
       regular session by its own local clock (holidays are not counted). */
    var EXCH = [
      ['NYSE', 40.71, -74.01, 'America/New_York', 930, 1600],
      ['TSX', 43.65, -79.38, 'America/Toronto', 930, 1600],
      ['B3', -23.55, -46.63, 'America/Sao_Paulo', 1000, 1700],
      ['LSE', 51.51, -0.09, 'Europe/London', 800, 1630],
      ['XETRA', 50.11, 8.68, 'Europe/Berlin', 900, 1730],
      ['NSE', 19.06, 72.87, 'Asia/Kolkata', 915, 1530],
      ['SSE', 31.23, 121.47, 'Asia/Shanghai', 930, 1500],
      ['HKEX', 22.28, 114.16, 'Asia/Hong_Kong', 930, 1600],
      ['TSE', 35.68, 139.77, 'Asia/Tokyo', 900, 1530],
      ['ASX', -33.87, 151.21, 'Australia/Sydney', 1000, 1600]
    ].map(function (e) { return { name: e[0], lat: e[1], lon: e[2], tz: e[3], open: e[4], close: e[5], v: geo(e[1], e[2]), live: false }; });
    var ARCS = [['NYSE', 'LSE'], ['LSE', 'XETRA'], ['XETRA', 'NSE'], ['NSE', 'HKEX'], ['HKEX', 'TSE'], ['TSE', 'ASX'],
                ['NYSE', 'B3'], ['NYSE', 'TSX'], ['LSE', 'HKEX'], ['NYSE', 'TSE'], ['SSE', 'HKEX'], ['LSE', 'B3']];
    function exch(n) { for (var i = 0; i < EXCH.length; i++) if (EXCH[i].name === n) return EXCH[i]; return null; }
    /* World markets from the server (globe_markets.py): real holidays, lunch
       breaks, early closes, next open/close times and each exchange's index.
       Without it (login page, or the feed failed) the beacons fall back to
       the local-clock guess below. Polled every minute, and again right
       after any countdown reaches zero so a bell flips the beacon on time. */
    var MK = {}, IDX = {}, RELAY = [], mkSkew = 0, mkAt = 0, mkTimer = 0, mkNext = 0;
    var MK_URL = host.getAttribute('data-markets-url') || '';
    function setMarkets(p) {
      if (!p || !p.exchanges || !p.exchanges.length) return;
      var m = {};
      p.exchanges.forEach(function (st) { m[st.code] = st; });
      MK = m; IDX = p.indices || {}; RELAY = p.relay || [];
      mkAt = Date.now();
      if (p.server_epoch) mkSkew = p.server_epoch - Date.now() / 1000;
      // The next scheduled change anywhere: refetch just after it.
      mkNext = 0;
      Object.keys(MK).forEach(function (k) {
        [MK[k].opens_at, MK[k].closes_at].forEach(function (t) { if (t && (!mkNext || t < mkNext)) mkNext = t; });
      });
      sessionAt = 0;
      if (exOpen) renderExch();
      document.dispatchEvent(new CustomEvent('cmd27:markets', { detail: p }));
    }
    function nowSec() { return Date.now() / 1000 + mkSkew; }
    function pollMarkets() {
      if (!MK_URL || document.hidden) return;
      fetch(MK_URL, { credentials: 'same-origin', headers: { Accept: 'application/json' } })
        .then(function (r) { return r.ok ? r.json() : null; })
        .then(function (p) { if (p) setMarkets(p); })
        .catch(function () { /* keep the last good state */ });
    }
    try { setMarkets(JSON.parse(host.getAttribute('data-markets') || '{}')); } catch (e) { /* fall back to the local clock */ }
    if (MK_URL && !decor) {
      setInterval(function () {
        var due = mkNext && nowSec() > mkNext + 2;
        if (Date.now() - mkAt > 60000 || (due && Date.now() - mkAt > 5000)) pollMarkets();
      }, 5000);
      document.addEventListener('visibilitychange', function () { if (!document.hidden && Date.now() - mkAt > 30000) pollMarkets(); });
    }
    function exState(code) { return MK[code] || null; }
    function dur(sec) {
      sec = Math.max(0, Math.round(sec));
      var d = Math.floor(sec / 86400), h = Math.floor(sec % 86400 / 3600), m = Math.floor(sec % 3600 / 60);
      if (d) return d + 'd ' + h + 'h';
      if (h) return h + 'h ' + (m < 10 ? '0' : '') + m + 'm';
      return m ? m + 'm' : '<1m';
    }
    function pctTxt(v) { return v == null ? '—' : (v >= 0 ? '+' : '') + Number(v).toFixed(2) + '%'; }
    // One short tag per beacon: what it is doing and when that changes.
    function exTag(e) {
      var st = exState(e.name), t = nowSec();
      if (!st) return e.live ? e.name + ' · OPEN' : null;
      if (st.status === 'open') return e.name + ' · OPEN' + (st.closes_at ? ' · ' + dur(st.closes_at - t) : '');
      if (st.status === 'lunch') return e.name + ' · LUNCH · ' + (st.opens_at ? dur(st.opens_at - t) : '');
      if (st.status === 'holiday') return e.name + ' · HOLIDAY';
      if (st.opens_at && st.opens_at - t < 3 * 3600) return e.name + ' · OPENS ' + dur(st.opens_at - t);
      return null;
    }
    var sessionAt = 0;
    function refreshSessions(now) {
      EXCH.forEach(function (e) {
        var st = exState(e.name);
        if (st) {
          // The server's answer, advanced by the clock between polls.
          var t = nowSec();
          if (st.status === 'open' && st.closes_at && t >= st.closes_at) e.live = false;
          else if (st.status !== 'open' && st.status !== 'holiday' && st.opens_at && t >= st.opens_at) e.live = true;
          else e.live = st.status === 'open';
          e.state = st;
          return;
        }
        try {
          var parts = new Intl.DateTimeFormat('en-US', { timeZone: e.tz, weekday: 'short', hour: '2-digit', minute: '2-digit', hourCycle: 'h23' }).formatToParts(now);
          var get = function (t) { for (var i = 0; i < parts.length; i++) if (parts[i].type === t) return parts[i].value; return ''; };
          var wd = get('weekday'), hm = parseInt(get('hour'), 10) * 100 + parseInt(get('minute'), 10);
          e.live = wd !== 'Sat' && wd !== 'Sun' && hm >= e.open && hm < e.close;
        } catch (err) { e.live = false; }
      });
    }
    // Great-circle arc lifted off the surface.
    function arcPoint(a, b, t, lift) {
      var d = Math.acos(Math.max(-1, Math.min(1, a[0] * b[0] + a[1] * b[1] + a[2] * b[2])));
      var sd = Math.sin(d) || 1e-6, k1 = Math.sin((1 - t) * d) / sd, k2 = Math.sin(t * d) / sd;
      var h = 1 + lift * Math.sin(Math.PI * t) * Math.min(1, d / 1.2);
      return [(a[0] * k1 + b[0] * k2) * h, (a[1] * k1 + b[1] * k2) * h, (a[2] * k1 + b[2] * k2) * h];
    }
    var tex = null, TW = 0, TH = 0;
    var eCanvas = document.createElement('canvas'), eCtx = eCanvas.getContext('2d');
    var eImg = null;
    (function loadEarth() {
      var img = new Image();
      img.decoding = 'async';
      img.onload = function () {
        try {
          var c = document.createElement('canvas'); c.width = img.width; c.height = img.height;
          var g = c.getContext('2d'); g.drawImage(img, 0, 0);
          tex = g.getImageData(0, 0, c.width, c.height).data; TW = c.width; TH = c.height / 2;
          if (reduceMotion && ctx) draw(0, 0);
        } catch (e) { tex = null; }
      };
      var small = Math.min(window.innerWidth, window.innerHeight) < 600;
      img.src = (host.getAttribute('data-earth-src') || '/static/img/' + (small ? 'earth_1024.webp' : 'earth.webp'));
    })();

    /* Viewport renderer: one ray per screen pixel of the canvas (not per
       pixel of the disc), so zooming in stays sharp and costs the same.
       Rays and the lat/lon lookup are cached per (size, R, tilt); a frame
       is then a texture lookup plus lighting. Spinning only shifts
       longitude, so it never invalidates the cache. */
    var eW = 0, eH = 0, eS = 1, eKey = '', eRay = null, eRow = null, eCol = null, lowres = false, eBox = [0, 0, 0, 0];
    // Adaptive quality: a device that struggles gets a softer Earth, not a stutter.
    var eQuality = 1, eCost = 0, eFrames = 0;
    function buildViewport(R, cx0, cy0) {
      var dpr = Math.min(window.devicePixelRatio || 1, 2);
      var budget = (window.innerWidth < 760 ? 260000 : 520000) * eQuality / (lowres ? 4 : 1);
      eS = Math.min(dpr, Math.sqrt(budget / Math.max(1, W * H)));
      eW = Math.max(1, Math.round(W * eS)); eH = Math.max(1, Math.round(H * eS));
      if (eCanvas.width !== eW || eCanvas.height !== eH) { eCanvas.width = eW; eCanvas.height = eH; }
      eImg = eCtx.createImageData(eW, eH);
      var n = eW * eH;
      eRay = new Float32Array(n * 4); eRow = new Int32Array(n); eCol = new Float32Array(n);
      var cX = Math.cos(rotX), sX = Math.sin(rotX), PI = Math.PI, aa = 1.5 / (R * eS);
      // Only the silhouette's bounding box can hold Earth pixels.
      var rS = R * EARTH_SIL * 1.02;
      eBox = [Math.max(0, Math.floor((cx0 - rS) * eS)), Math.max(0, Math.floor((cy0 - rS) * eS)),
              Math.min(eW, Math.ceil((cx0 + rS) * eS)), Math.min(eH, Math.ceil((cy0 + rS) * eS))];
      for (var j = eBox[1]; j < eBox[3]; j++) {
        for (var i = eBox[0]; i < eBox[2]; i++) {
          var p = j * eW + i, o = p * 4;
          var u = ((i + 0.5) / eS - cx0) / R, v = ((j + 0.5) / eS - cy0) / R;
          var k = (u * u + v * v) / 10.24;
          var A = k + 1, B = -6.4 * k, C = 10.24 * k - 1, disc = B * B - 4 * A * C;
          if (disc < 0) { eRay[o + 3] = 0; continue; }
          var z = (-B + Math.sqrt(disc)) / (2 * A), f = (3.2 - z) / 3.2;
          var x1 = u * f, y1 = v * f;
          eRay[o] = x1; eRay[o + 1] = y1; eRay[o + 2] = z;
          var rr = Math.sqrt(u * u + v * v) / EARTH_SIL;
          eRay[o + 3] = Math.max(0.001, Math.min(1, (1 - rr) / aa));
          var y = y1 * cX + z * sX, z1 = -y1 * sX + z * cX;
          var lat = Math.asin(y < -1 ? 1 : (y > 1 ? -1 : -y));
          var ty = ((PI / 2 - lat) / PI * TH) | 0; if (ty >= TH) ty = TH - 1;
          eRow[p] = ty * TW;
          eCol[p] = (PI - Math.atan2(z1, x1)) / (2 * PI) * TW;
        }
      }
    }

    function drawEarth(cx, cy, R) {
      if (!tex) return false;
      // Rays are built around the resting centre; pointer parallax is a shift.
      var cx0 = W / 2 + shiftX, cy0 = H * 0.47;
      var t0 = performance.now();
      var key = W + 'x' + H + ':' + R.toFixed(1) + ':' + rotX.toFixed(4) + ':' + shiftX.toFixed(1) + ':' + eQuality.toFixed(2) + (lowres ? ':lo' : '');
      if (key !== eKey) { buildViewport(R, cx0, cy0); eKey = key; }
      var data = eImg.data, ray = eRay, row = eRow, col = eCol;
      var Lx = sunCam[0], Ly = sunCam[1], Lz = sunCam[2];
      var Hx = Lx, Hy = Ly, Hz = Lz + 1, hl = Math.sqrt(Hx * Hx + Hy * Hy + Hz * Hz) || 1; Hx /= hl; Hy /= hl; Hz /= hl;
      var tw = TW, rowB = TW * TH * 4;
      var shift = (rotY / (2 * Math.PI)) * tw; shift = shift - Math.floor(shift / tw) * tw;
      for (var jj = eBox[1]; jj < eBox[3]; jj++) for (var p = jj * eW + eBox[0], pe = jj * eW + eBox[2]; p < pe; p++) {
        var o = p * 4, a = ray[o + 3];
        if (a === 0) { data[o + 3] = 0; continue; }
        var x1 = ray[o], y1 = ray[o + 1], z2 = ray[o + 2];
        var tx = (col[p] - shift) | 0; if (tx < 0) tx += tw; if (tx >= tw) tx -= tw;
        var ti = (row[p] + tx) * 4;
        var r = tex[ti], g = tex[ti + 1], b = tex[ti + 2], lights = tex[rowB + ti] / 255;
        var raw = x1 * Lx + y1 * Ly + z2 * Lz, dif = raw < 0 ? 0 : raw;
        var shade = 0.34 + 0.95 * dif;
        var nightness = 0.5 - raw * 4; nightness = nightness < 0 ? 0 : (nightness > 1 ? 1 : nightness);
        var lg = lights * (0.35 + 1.35 * nightness);
        var R2 = r * shade + 210 * lg, G2 = g * shade + 255 * lg, B2 = b * shade + 72 * lg;
        var tb = raw < 0 ? -raw : raw;
        if (tb < 0.07 && g > b) { tb = (1 - tb / 0.07) * 0.35; R2 += 90 * tb; G2 += 50 * tb; }
        if (b > g) {
          var sp = x1 * Hx + y1 * Hy + z2 * Hz;
          if (sp > 0.97) { sp = Math.pow(sp, 220) * 80; R2 += sp * 0.6; G2 += sp * 0.9; B2 += sp; }
        }
        var limb = 1 - z2; limb = limb * limb * limb;
        R2 += 20 * limb; G2 += 120 * limb; B2 += 170 * limb;
        data[o] = R2 > 255 ? 255 : R2; data[o + 1] = G2 > 255 ? 255 : G2; data[o + 2] = B2 > 255 ? 255 : B2;
        data[o + 3] = a * 255;
      }
      // Push only the box that holds the Earth.
      var bw0 = eBox[2] - eBox[0], bh0 = eBox[3] - eBox[1];
      if (bw0 > 0 && bh0 > 0) {
        eCtx.clearRect(0, 0, eW, eH);
        eCtx.putImageData(eImg, 0, 0, eBox[0], eBox[1], bw0, bh0);
      }
      ctx.drawImage(eCanvas, cx - cx0, cy - cy0, W, H);
      // (cx0 already includes the slide; the offset is only pointer parallax)
      if (!lowres) {
        eCost = eCost * 0.9 + (performance.now() - t0) * 0.1;
        if (++eFrames > 30) {
          eFrames = 0;
          if (eCost > 11 && eQuality > 0.4) eQuality = Math.max(0.4, eQuality * 0.8);
          else if (eCost < 4 && eQuality < 1) eQuality = Math.min(1, eQuality * 1.15);
        }
      }
      return true;
    }

    // "24H prices" (avatar menu): a stock trading pre-market / after hours /
    // overnight counts with that move everywhere on the globe — pins, sector
    // signs, the Fly-to-a-sector dock and the sector panel. Off: last session.
    function show24h() { return document.documentElement.getAttribute('data-show-24h') === '1'; }
    function disp(t) {
      var x = t && t.ext_pct;
      if (!t || !t.ext || typeof x !== 'number' || !isFinite(x) || !(show24h() || t.change_pct == null)) return t;
      var o = {}; for (var k in t) o[k] = t[k];
      o.change_pct = x; o.session = t.ext;
      if (typeof t.ext_price === 'number' && isFinite(t.ext_price)) o.price = t.ext_price;
      return o;
    }
    var lastSet = null;
    document.addEventListener('tradestaar:prefs', function () { if (lastSet) setData(lastSet); });
    function setData(items) {
      lastSet = items;
      var list = (items || []).filter(function (t) { return t && t.symbol; }).map(disp);
      var seen = {}, uniq = [];
      list.forEach(function (t) { if (!seen[t.symbol]) { seen[t.symbol] = 1; uniq.push(t); } });
      var n = uniq.length, golden = Math.PI * (3 - Math.sqrt(5));
      var placed = useRegions ? placeInRegions(uniq) : null;
      nodes = uniq.map(function (t, i) {
        var y = n === 1 ? 0 : 1 - (i / (n - 1)) * 2;
        var rad = Math.sqrt(1 - y * y);
        var th = golden * i;
        var prev = null;
        for (var j = 0; j < nodes.length; j++) if (nodes[j].symbol === t.symbol) prev = nodes[j];
        var pp = placed && placed[t.symbol];
        return {
          symbol: t.symbol,
          price: t.price,
          chg: t.change_pct, session: t.session === 'regular' ? null : t.session || null,
          value: t.value, weight: t.weight, dollars: t.dollars,
          source: t.source, asOf: t.as_of, fundWeight: t.weight_pct, replayDate: t.replayDate,
          earn: etfMode && !memberMode ? null : earnDays(String(t.symbol).toUpperCase()),
          score: etfMode && !memberMode ? null : SCORES[String(t.symbol).toUpperCase()] || null,
          region: pp ? pp.region : null, rank: pp ? pp.rank : 0,
          x: pp ? pp.v[0] : Math.cos(th) * rad, y: pp ? pp.v[1] : y * 0.92, z: pp ? pp.v[2] : Math.sin(th) * rad,
          flash: prev && prev.price !== t.price ? 1 : (prev ? prev.flash : 0.6)
        };
      });
      if (useRegions) buildCells();
      if (useRegions) {
        var sum = {};
        nodes.forEach(function (nd) {
          if (!nd.region) return;
          var st = sum[nd.region] = sum[nd.region] || { key: nd.region, name: REGIONS[nd.region].name, n: 0, s: 0, k: 0, x: 0, up: 0, dn: 0, v: 0, w: 0 };
          if (pMode) { st.v += Number(nd.value) || 0; st.w += Number(nd.weight) || 0; }
          st.n++; if (nd.chg != null && !/VIX/.test(nd.symbol)) { st.s += Number(nd.chg); st.k++; if (nd.chg > 0.05) st.up++; else if (nd.chg < -0.05) st.dn++; }
          if (nd.session) st.x++;
        });
        var list2 = Object.keys(sum).map(function (k) { var st = sum[k]; return { key: k, code: REGIONS[k].code || 'pending', name: st.name, n: st.n, avg: st.k ? st.s / st.k : null, ext: st.x, up: st.up, dn: st.dn, pm: pMode, value: pMode ? st.v : null, w: st.w }; })
          .sort(function (a, b) { return b.n - a.n; });
        document.dispatchEvent(new CustomEvent('cmd27:regions', { detail: { regions: list2, portfolio: pMode } }));
        if (focusKey) sendSector(focusKey);
      }
      var known = uniq.filter(function (t) { return t.change_pct != null; });
      var lgS = document.getElementById('cmd27-legend');
      if (lgS) lgS.classList.toggle('has-score', nodes.some(function (nd) { return !!nd.score; }));
      host.classList.toggle('is-waiting', !known.length);
      if (known.length) lastSync = Date.now();
      renderHud(known);
      if (selected) { if (nodeFor(selected)) renderCard(); else closeCard(); }
      if (reduceMotion && ctx) draw(0, 0);
    }

    /* Territory = the union of small discs around a sector's pins. The fill
       is one path per sector; the outline keeps only the arcs that are not
       inside another disc of the same sector, so it traces the real shape. */
    var CELL_N = 18;
    function buildCells() {
      var ang = layoutStep * 1.0 * 0.0174533, ca = Math.cos(ang), sa = Math.sin(ang), cosIn = Math.cos(ang * 0.995);
      nodes.forEach(function (nd) {
        var c = [nd.x, nd.y, nd.z], up = Math.abs(c[1]) > 0.95 ? [1, 0, 0] : [0, 1, 0];
        var e1 = [c[1] * up[2] - c[2] * up[1], c[2] * up[0] - c[0] * up[2], c[0] * up[1] - c[1] * up[0]];
        var l1 = Math.sqrt(e1[0] * e1[0] + e1[1] * e1[1] + e1[2] * e1[2]); e1 = [e1[0] / l1, e1[1] / l1, e1[2] / l1];
        var e2 = [c[1] * e1[2] - c[2] * e1[1], c[2] * e1[0] - c[0] * e1[2], c[0] * e1[1] - c[1] * e1[0]];
        nd.cell = [];
        for (var i = 0; i < CELL_N; i++) {
          var th = i / CELL_N * 6.2832, c2 = Math.cos(th), s2 = Math.sin(th);
          nd.cell.push([(c[0] * ca + (e1[0] * c2 + e2[0] * s2) * sa) * 1.004, (c[1] * ca + (e1[1] * c2 + e2[1] * s2) * sa) * 1.004, (c[2] * ca + (e1[2] * c2 + e2[2] * s2) * sa) * 1.004]);
        }
      });
      nodes.forEach(function (nd) {
        nd.outer = nd.cell.map(function (v) {
          var l = Math.sqrt(v[0] * v[0] + v[1] * v[1] + v[2] * v[2]);
          for (var j = 0; j < nodes.length; j++) {
            var o = nodes[j]; if (o === nd || o.region !== nd.region) continue;
            if ((v[0] * o.x + v[1] * o.y + v[2] * o.z) / l > cosIn) return false;
          }
          return true;
        });
      });
    }

    function renderHud(known) {
      if (!hud) return;
      hud.replaceChildren();
      function cell(label, value, cls) {
        var s = document.createElement('span');
        if (cls) s.className = cls;
        s.appendChild(document.createTextNode(label + ' '));
        var b = document.createElement('b'); b.textContent = value; s.appendChild(b);
        hud.appendChild(s);
      }
      if (!known.length) { cell('Status', etfMode ? 'Awaiting market data' : 'Awaiting live quotes'); return; }
      var up = 0, down = 0, sum = 0;
      known.forEach(function (t) { var v = Number(t.change_pct); sum += v; if (v > 0) up++; else if (v < 0) down++; });
      var avg = sum / known.length;
      cell('Nodes', String(known.length));
      cell('Adv', String(up), 'is-up');
      cell('Dec', String(down), 'is-down');
      cell('Avg', (avg >= 0 ? '+' : '') + avg.toFixed(2) + '%', avg > 0 ? 'is-up' : (avg < 0 ? 'is-down' : ''));
      var syncCell = document.createElement('span');
      syncCell.setAttribute('data-cc3d-sync', '');
      hud.appendChild(syncCell);
      updateSync();
    }
    function updateSync() {
      var el = hud && hud.querySelector('[data-cc3d-sync]');
      if (!el || !lastSync) return;
      var s = Math.round((Date.now() - lastSync) / 1000);
      if (etfMode) { el.textContent = replayMode ? 'Historical replay' : memberMode ? 'Stocks' : 'ETF quotes'; return; }
      el.textContent = 'Sync ';
      var b = document.createElement('b');
      b.textContent = s < 5 ? 'live' : (s < 60 ? s + 's' : Math.floor(s / 60) + 'm');
      el.appendChild(b);
    }
    setInterval(updateSync, 5000);

    if (!decor) {
      requestAnimationFrame(function () { if (!lastSet) setData(readTapeFromDom()); });
      document.addEventListener('tradestaar:tape', function (e) { lastTape = e.detail; if (!pMode && !etfMode) setData(e.detail); });
    }

    // ── Interaction: drag spins; a tap (barely moves) picks a ticker ──
    var hits = [];            // screen positions of near-side nodes, rebuilt every frame
    var exHits = [];          // near-side exchange beacons (+ their tag boxes)
    var hovered = null, selected = null;
    function exchAt(clientX, clientY, radius) {
      var r = canvas.getBoundingClientRect(), x = clientX - r.left, y = clientY - r.top, best = null, bestD = radius * radius;
      for (var i = 0; i < exHits.length; i++) {
        var h = exHits[i], b = h.box;
        if (b && x >= b[0] && x <= b[2] && y >= b[1] && y <= b[3]) return h.code;
        var dx = h.x - x, dy = h.y - y, d2 = dx * dx + dy * dy;
        if (d2 < bestD) { bestD = d2; best = h.code; }
      }
      return best;
    }
    var downX = 0, downY = 0, downT = 0, moved = 0, ptrs = {}, pinch0 = null, lastTap = 0;
    var _tw = {}, _twN = 0;
    function textW(key, txt) {
      var v = _tw[key]; if (v !== undefined) return v;
      if (++_twN > 2000) { _tw = {}; _twN = 0; }
      return (_tw[key] = ctx.measureText(txt).width);
    }
    function ptrsList() { return Object.keys(ptrs).map(function (k) { return ptrs[k]; }); }
    function pinching() { return !!pinch0; }
    var card = decor ? null : buildCard();

    function nearest(clientX, clientY, radius) {
      var r = canvas.getBoundingClientRect();
      var x = clientX - r.left, y = clientY - r.top, best = null, bestD = radius * radius;
      for (var i = 0; i < hits.length; i++) {
        var dx = hits[i].x - x, dy = hits[i].y - y, d2 = dx * dx + dy * dy;
        if (d2 < bestD) { bestD = d2; best = hits[i]; }
      }
      return best;
    }

    if (!decor) {
      host.addEventListener('pointerdown', function (e) {
        if (e.target.closest('.cc3d-card')) return;
        ptrs[e.pointerId] = { x: e.clientX, y: e.clientY };
        if (useRegions && Object.keys(ptrs).length === 2) {
          var pp = ptrsList(); pinch0 = { d: Math.hypot(pp[0].x - pp[1].x, pp[0].y - pp[1].y) || 1, z: zoomTo };
          dragging = false; moved = 99; return;
        }
        dragging = true; lx = downX = e.clientX; ly = downY = e.clientY; downT = Date.now(); moved = 0;
        host.setPointerCapture && host.setPointerCapture(e.pointerId);
      });
      host.addEventListener('pointermove', function (e) {
        if (ptrs[e.pointerId]) { ptrs[e.pointerId].x = e.clientX; ptrs[e.pointerId].y = e.clientY; }
        if (pinch0 && Object.keys(ptrs).length >= 2) {
          var pq = ptrsList(), dd = Math.hypot(pq[0].x - pq[1].x, pq[0].y - pq[1].y);
          zoomTo = clampZ(pinch0.z * dd / pinch0.d); zoom = zoomTo;
          if (zoomTo <= 1.02) clearFocus();
          if (selected) closeCard();
          if (reduceMotion) draw(0, 0);
          return;
        }
        if (!dragging) {
          if (e.pointerType === 'mouse') {
            var h = nearest(e.clientX, e.clientY, 16);
            hovered = h ? h.symbol : null;
            var rb = canvas.getBoundingClientRect(), mx = e.clientX - rb.left, my = e.clientY - rb.top, onTab = false;
            for (var sh = 0; sh < sectorHits.length; sh++) { var sb = sectorHits[sh].box; if (mx >= sb[0] && mx <= sb[2] && my >= sb[1] && my <= sb[3]) onTab = true; }
            var onEx = !h && exPanel && exchAt(e.clientX, e.clientY, 12);
            canvas.style.cursor = h || onTab || onEx ? 'pointer' : '';
            if (reduceMotion) draw(0, 0);
          }
          return;
        }
        var dx = e.clientX - lx, dy = e.clientY - ly; lx = e.clientX; ly = e.clientY;
        moved += Math.abs(dx) + Math.abs(dy);
        if (moved < 6) return;              // still a tap, not a drag
        if (selected) closeCard();
        var zf = 1 / zoom;
        rotY += dx * 0.008 * zf; rotX = Math.max(-1.1, Math.min(1.1, rotX + dy * 0.006 * zf));
        velY = dx * 0.4 * zf;
        if (reduceMotion) draw(0, 0);
      });
      host.addEventListener('pointerup', function (e) {
        delete ptrs[e.pointerId];
        if (Object.keys(ptrs).length < 2) pinch0 = null;
        if (e.target.closest('.cc3d-card')) return;
        var wasTap = dragging && moved < 6 && Date.now() - downT < 600;
        dragging = false;
        if (wasTap) {
          var r0 = canvas.getBoundingClientRect(), tx0 = e.clientX - r0.left, ty0 = e.clientY - r0.top;
          // Sector tag → fly into that sector.
          for (var si = 0; si < sectorHits.length; si++) {
            var bx = sectorHits[si].box;
            if (tx0 >= bx[0] - 4 && tx0 <= bx[2] + 4 && ty0 >= bx[1] - 4 && ty0 <= bx[3] + 4) { lastTap = 0; focusRegion(sectorHits[si].key); return; }
          }
          var h = nearest(e.clientX, e.clientY, e.pointerType === 'mouse' ? 16 : 26);
          // An exchange beacon (or its tag) beats a pin only when it is closer.
          var exc = exPanel && exchAt(e.clientX, e.clientY, e.pointerType === 'mouse' ? 12 : 20);
          if (exc && h) {
            var rq = canvas.getBoundingClientRect(), ex2 = null;
            exHits.forEach(function (eh) { if (eh.code === exc) ex2 = eh; });
            var dPin = Math.hypot(h.x - (e.clientX - rq.left), h.y - (e.clientY - rq.top));
            var dEx = ex2 ? Math.hypot(ex2.x - (e.clientX - rq.left), ex2.y - (e.clientY - rq.top)) : 1e9;
            if (ex2 && ex2.box && e.clientX - rq.left >= ex2.box[0] && e.clientX - rq.left <= ex2.box[2] && e.clientY - rq.top >= ex2.box[1] && e.clientY - rq.top <= ex2.box[3]) dEx = 0;
            if (dPin < dEx) exc = null; else h = null;
          }
          if (exc) { lastTap = 0; openExch(exc); return; }
          if (h) { lastTap = 0; if (etfMode && !memberMode && !replayMode) exploreFund(h.symbol); else openCard(h.symbol); return; }
          // Double-tap on open globe: zoom in; double-tap when deep: back out.
          var now = Date.now();
          if (useRegions && now - lastTap < 320) { lastTap = 0; if (zoomTo >= 3) { zoomTo = 1; clearFocus(); } else zoomTo = clampZ(zoomTo * 1.6); if (reduceMotion) draw(0, 0); return; }
          lastTap = now;
          closeCard();
        } else if (!selected && !reduceMotion && Math.abs(velY) < 0.06 && zoomTo <= 1.15 && !focusKey) velY = 0.1;
      });
      host.addEventListener('pointercancel', function (e) { delete ptrs[e.pointerId]; pinch0 = null; dragging = false; });
      // Trackpad pinch (ctrl+wheel) always zooms; a plain wheel zooms only
      // once you are already zoomed in, so the page still scrolls normally.
      host.addEventListener('wheel', function (e) {
        if (!useRegions || !(e.ctrlKey || zoomTo > 1.01)) return;
        e.preventDefault();
        zoomTo = clampZ(zoomTo * Math.exp(-e.deltaY * (e.ctrlKey ? 0.01 : 0.0018)));
        if (zoomTo <= 1.02) { zoomTo = 1; clearFocus(); }
        if (reduceMotion) draw(0, 0);
      }, { passive: false });
      host.addEventListener('pointerleave', function () { hovered = null; canvas.style.cursor = ''; });
      document.addEventListener('pointerdown', function (e) { if (selected && !host.contains(e.target)) closeCard(); });
      document.addEventListener('keydown', function (e) {
        if (e.key !== 'Escape') return;
        if (selected) closeCard(); else if (exOpen) closeExch();
      });
    }

    // ── The ticker card ──
    function buildCard() {
      var el = document.createElement('div');
      el.className = 'cc3d-card';
      el.hidden = true;
      el.setAttribute('role', 'dialog');
      el.setAttribute('aria-label', 'Ticker actions');
      host.appendChild(el);
      return el;
    }
    function nodeFor(sym) { for (var i = 0; i < nodes.length; i++) if (nodes[i].symbol === sym) return nodes[i]; return null; }
    function urlFor(tpl, sym) { return (tpl || '').replace('__T__', encodeURIComponent(sym)); }
    function renderCard() {
      var nd = selected && nodeFor(selected);
      if (!card || !nd) return;
      card.replaceChildren();
      var head = document.createElement('div'); head.className = 'cc3d-card__head';
      var sym = document.createElement('strong'); sym.textContent = nd.symbol;
      var close = document.createElement('button'); close.type = 'button'; close.className = 'cc3d-card__close';
      close.setAttribute('aria-label', 'Close'); close.textContent = '×';
      close.addEventListener('click', closeCard);
      var sector = document.createElement('small'); sector.className = 'cc3d-card__sector';
      sector.textContent = nd.region && REGIONS[nd.region] ? REGIONS[nd.region].name : '';
      head.append(sym, sector, close);
      var quote = document.createElement('div'); quote.className = 'cc3d-card__quote';
      var px = document.createElement('span'); px.className = 'cc3d-card__px';
      px.textContent = nd.price != null ? Number(nd.price).toFixed(2) : '—';
      var ch = document.createElement('span');
      ch.className = 'cc3d-card__chg ' + (nd.chg == null ? 'is-unknown' : (nd.chg > 0 ? 'is-up' : (nd.chg < 0 ? 'is-down' : '')));
      ch.textContent = nd.chg != null ? (nd.chg >= 0 ? '+' : '') + Number(nd.chg).toFixed(2) + '%' : '—';
      quote.append(px, ch);
      var src = document.createElement('small'); src.className = 'cc3d-card__src';
      src.textContent = 'From the live tape' + (lastSync ? ' · synced ' + new Date(lastSync).toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' }) : '');
      if (replayMode) {
        src.textContent = nd.replayDate + ' · ' + nd.source + ' · price return';
      } else if (etfMode) {
        src.textContent = nd.source || 'Quote unavailable';
        if (nd.fundWeight != null) src.textContent += ' · ' + nd.fundWeight.toFixed(2) + '% of fund';
        if (nd.asOf) src.textContent += ' · ' + new Date(nd.asOf * 1000).toLocaleTimeString('en-US', {timeZone: 'America/New_York'}) + ' ET';
      }
      if (pMode && nd.value != null) {
        var usd = function (v, sign) { var a = Math.abs(v); return (sign ? (v > 0 ? '+' : v < 0 ? '−' : '') : '') + '$' + a.toLocaleString('en-US', { maximumFractionDigits: a >= 1000 ? 0 : 2 }); };
        src.textContent = usd(nd.value) + (nd.weight != null ? ' · ' + Number(nd.weight).toFixed(1) + '% of your portfolio' : '') +
          (nd.dollars != null ? ' · ' + usd(nd.dollars, true) + ' today' : '');
      }
      if (nd.earn != null) src.textContent += ' · reports ' + (nd.earn === 0 ? 'today' : nd.earn === 1 ? 'tomorrow' : 'in ' + nd.earn + ' days');
      var scoreEl = null;
      if (nd.score && nd.score.s) {
        scoreEl = document.createElement('small'); scoreEl.className = 'cc3d-card__score';
        scoreEl.textContent = 'Setup score ' + nd.score.s + '/10 · ' + nd.score.g + (nd.score.setup ? ' · ' + nd.score.setup : '') + ' (last scan)';
      }
      var acts = document.createElement('div'); acts.className = 'cc3d-card__actions';
      function link(label, href, primary) {
        var a = document.createElement('a'); a.href = href; a.textContent = label;
        a.className = 'cc3d-card__btn' + (primary ? ' is-primary' : '');
        acts.appendChild(a);
      }
      link('Chart', urlFor(host.dataset.chartUrl, nd.symbol), true);
      link('Fundamentals', urlFor(host.dataset.researchUrl, nd.symbol), false);
      if (host.dataset.watchUrl) {
        var f = document.createElement('form'); f.method = 'post'; f.action = host.dataset.watchUrl; f.className = 'cc3d-card__form';
        function hidden(n, v) { var i = document.createElement('input'); i.type = 'hidden'; i.name = n; i.value = v; f.appendChild(i); }
        var tok = document.querySelector('meta[name="csrf-token"]');
        hidden('csrf_token', tok ? tok.content : '');
        hidden('tickers', nd.symbol);
        hidden('next', location.pathname + location.search);
        var b = document.createElement('button'); b.type = 'submit'; b.className = 'cc3d-card__btn'; b.textContent = '+ Watchlist';
        b.title = 'Add ' + nd.symbol + ' to your active watchlist';
        f.appendChild(b); acts.appendChild(f);
      }
      if (sceneMode()) {
        var on = !!starred[nd.symbol];
        var st = document.createElement('button'); st.type = 'button';
        st.className = 'cc3d-card__btn cc3d-card__star' + (on ? ' is-on' : '');
        st.textContent = on ? '★ In your orbit' : '☆ Add to orbit';
        st.title = on ? 'Remove ' + nd.symbol + ' from the chips around the globe' : 'Keep ' + nd.symbol + ' in the chips around the globe';
        st.addEventListener('click', function () {
          document.dispatchEvent(new CustomEvent('cmd27:orbit-toggle', { detail: { symbol: nd.symbol } }));
        });
        acts.insertBefore(st, acts.firstChild);
      }
      card.append(head, quote, src);
      if (scoreEl) card.append(scoreEl);
      card.append(acts);
    }
    function sceneMode() { return document.documentElement.classList.contains('cc-scene') && useRegions; }
    // Fly to a ticker: spin the globe until its pin faces you, then open its card.
    var flyTo = null;
    document.addEventListener('cmd27:focus', function (e) {
      var sym = String((e.detail && e.detail.symbol) || '').toUpperCase(), nd = nodeFor(sym);
      if (!nd) return;
      if (etfMode && !memberMode && !replayMode) { exploreFund(sym); return; }
      flyToVec([nd.x, nd.y, nd.z], Math.max(zoomTo, 1.8), function () { openCard(sym); });
    });
    function placeCard() {
      if (!card || card.hidden || !selected) return;
      if (window.matchMedia('(max-width: 640px)').matches) { card.style.left = ''; card.style.top = ''; card.classList.add('is-sheet'); return; }
      card.classList.remove('is-sheet');
      var h = null; for (var i = 0; i < hits.length; i++) if (hits[i].symbol === selected) h = hits[i];
      if (!h) return;
      var cw = card.offsetWidth || 220, chh = card.offsetHeight || 150;
      var x = h.x + 18, y = h.y - chh / 2;
      if (x + cw > W) x = h.x - 18 - cw;
      card.style.left = Math.max(0, Math.min(W - cw, x)) + 'px';
      card.style.top = Math.max(0, Math.min(H - chh, y)) + 'px';
    }
    function openCard(sym) {
      if (exOpen) closeExch();
      selected = sym; velY = 0;
      host.classList.add('has-selection');
      renderCard(); card.hidden = false; placeCard();
      var first = card.querySelector('.cc3d-card__btn'); if (first && document.activeElement !== first && finePointer) first.focus({ preventScroll: true });
      if (reduceMotion) draw(0, 0);
    }
    function closeCard() {
      if (!selected) return;
      selected = null; if (card) card.hidden = true;
      host.classList.remove('has-selection');
      if (!reduceMotion) velY = 0.1; else draw(0, 0);
    }

    // ── The exchange panel: tap a beacon ──
    var exPanel = decor ? null : document.getElementById('cmd27-exch');
    var exOpen = null, exTick = 0;
    function exEl(id) { return document.getElementById(id); }
    function localClock(epoch, tz) {
      try { return new Date(epoch * 1000).toLocaleString([], { weekday: 'short', hour: 'numeric', minute: '2-digit', timeZone: tz }); }
      catch (e) { return new Date(epoch * 1000).toLocaleString(); }
    }
    function yourClock(epoch) {
      return new Date(epoch * 1000).toLocaleString([], { weekday: 'short', hour: 'numeric', minute: '2-digit' });
    }
    function sparkSvg(svg, q) {
      svg.replaceChildren();
      var pts = q && q.spark;
      if (!pts || pts.length < 2) { svg.setAttribute('data-empty', ''); return; }
      svg.removeAttribute('data-empty');
      var lo = Math.min.apply(null, pts), hi = Math.max.apply(null, pts);
      if (q.prev_close) { lo = Math.min(lo, q.prev_close); hi = Math.max(hi, q.prev_close); }
      var span = hi - lo || 1, ns = 'http://www.w3.org/2000/svg';
      function yv(v) { return (40 - (v - lo) / span * 36).toFixed(1); }
      var up = q.change_pct == null ? null : q.change_pct >= 0;
      var col = up == null ? '#39c6ff' : (up ? '#22e39a' : '#ff5470');
      if (q.prev_close) {
        var base = document.createElementNS(ns, 'line');
        base.setAttribute('x1', '0'); base.setAttribute('x2', '200');
        base.setAttribute('y1', yv(q.prev_close)); base.setAttribute('y2', yv(q.prev_close));
        base.setAttribute('stroke', 'rgba(188,208,238,.35)'); base.setAttribute('stroke-dasharray', '3 3'); base.setAttribute('stroke-width', '1');
        svg.appendChild(base);
      }
      var d = pts.map(function (v, i) { return (i ? 'L' : 'M') + (i / (pts.length - 1) * 200).toFixed(1) + ' ' + yv(v); }).join(' ');
      var area = document.createElementNS(ns, 'path');
      area.setAttribute('d', d + ' L200 44 L0 44 Z'); area.setAttribute('fill', col); area.setAttribute('fill-opacity', '0.12');
      var line = document.createElementNS(ns, 'path');
      line.setAttribute('d', d); line.setAttribute('fill', 'none'); line.setAttribute('stroke', col); line.setAttribute('stroke-width', '1.8');
      line.setAttribute('vector-effect', 'non-scaling-stroke');
      svg.append(area, line);
    }
    function renderExch() {
      if (!exPanel || !exOpen) return;
      var st = exState(exOpen), e = exch(exOpen), q = IDX[exOpen], t = nowSec();
      exEl('cmd27-exch-name').textContent = exOpen;
      exEl('cmd27-exch-city').textContent = st ? st.city : '';
      var s = exEl('cmd27-exch-status'), txt = '', cls = '';
      if (!st) {
        txt = e && e.live ? 'Open (by local clock)' : 'Closed (by local clock)';
      } else if (e && e.live) {
        cls = 'is-open';
        txt = '● Open' + (st.closes_at && st.closes_at > t ? ' · closes in ' + dur(st.closes_at - t) : '');
      } else if (st.status === 'lunch') {
        txt = 'Lunch break · reopens in ' + dur(st.opens_at - t);
      } else {
        if (st.status === 'holiday') cls = 'is-holiday';
        txt = (st.status === 'holiday' ? 'Closed · ' + st.holiday : 'Closed') +
          (st.opens_at ? ' · opens in ' + dur(st.opens_at - t) : '');
      }
      if (st && st.note) txt += ' · ' + st.note;
      s.textContent = txt; s.className = 'cmd27-exch__status' + (cls ? ' ' + cls : '');
      exEl('cmd27-exch-idx-name').textContent = st && st.index ? st.index.name : '';
      exEl('cmd27-exch-idx-px').textContent = q ? Number(q.price).toLocaleString('en-US', { maximumFractionDigits: 2 }) : '—';
      var ch = exEl('cmd27-exch-idx-chg');
      ch.textContent = q ? pctTxt(q.change_pct) : 'no quote yet';
      ch.className = q && q.change_pct != null ? (q.change_pct > 0 ? 'is-up' : (q.change_pct < 0 ? 'is-down' : '')) : '';
      sparkSvg(exEl('cmd27-exch-spark'), q);
      // Where this market sits in the day's relay.
      var from = [], to = [];
      RELAY.forEach(function (p) { if (p[1] === exOpen) from.push(p[0]); if (p[0] === exOpen) to.push(p[1]); });
      var rel = [];
      from.forEach(function (c) {
        var qc = IDX[c], sc = exState(c);
        if (qc && sc) rel.push('Baton from ' + sc.name + ' (' + (sc.index ? sc.index.name : c) + ' ' + pctTxt(qc.change_pct) + ')');
      });
      to.forEach(function (c) {
        var sc = exState(c);
        if (sc) rel.push('hands off to ' + sc.name + (sc.status !== 'open' && sc.opens_at ? ' at ' + yourClock(sc.opens_at) : ''));
      });
      var relTxt = rel.join(' · ');
      exEl('cmd27-exch-relay').textContent = relTxt ? relTxt.charAt(0).toUpperCase() + relTxt.slice(1) : '';
      var foot = [];
      if (st) {
        if (st.status !== 'open' && st.opens_at) foot.push('Next open ' + localClock(st.opens_at, st.tz) + ' local · ' + yourClock(st.opens_at) + ' your time');
        foot.push(st.verified ? 'Holidays: ' + st.source + ', through ' + st.verified_through
                              : 'Holiday calendar not loaded past ' + st.verified_through + ' — check the exchange before trading');
      }
      if (q) foot.push('Index via Yahoo, may be delayed' + (q.as_of ? ' · as of ' + yourClock(q.as_of) : ''));
      exEl('cmd27-exch-foot').textContent = foot.join(' · ');
    }
    function openExch(code) {
      if (!exPanel) return;
      if (selected) closeCard();
      exOpen = code; velY = 0;
      renderExch(); exPanel.hidden = false;
      clearInterval(exTick); exTick = setInterval(renderExch, 1000);
      var e = exch(code); if (e) flyToVec(e.v, Math.max(zoomTo, 1));
      if (!IDX[code] && Date.now() - mkAt > 15000) pollMarkets();
      if (reduceMotion) draw(0, 0);
    }
    function closeExch() {
      if (!exOpen) return;
      exOpen = null; clearInterval(exTick);
      if (exPanel) exPanel.hidden = true;
      if (!reduceMotion) velY = 0.1; else draw(0, 0);
    }
    if (exPanel) {
      var exX = document.getElementById('cmd27-exch-close');
      if (exX) exX.addEventListener('click', closeExch);
    }

    function project(x, y, z, R, cx, cy) {
      // rotate Y then X
      var cY = Math.cos(rotY), sY = Math.sin(rotY), cX = Math.cos(rotX), sX = Math.sin(rotX);
      var x1 = x * cY + z * sY, z1 = -x * sY + z * cY;
      var y1 = y * cX - z1 * sX, z2 = y * sX + z1 * cX;
      var persp = 3.2 / (3.2 - z2);
      return [cx + x1 * R * persp, cy + y1 * R * persp, z2, persp];
    }

    function draw(time, dt) {
      if (flyTo) {
        flyTo.t = Math.min(1, flyTo.t + (reduceMotion ? 1 : dt / 1.1));
        var ez = flyTo.t < 0.5 ? 2 * flyTo.t * flyTo.t : 1 - Math.pow(-2 * flyTo.t + 2, 2) / 2;
        rotY = flyTo.fromY + (flyTo.toY - flyTo.fromY) * ez;
        rotX = flyTo.fromX + (flyTo.toX - flyTo.fromX) * ez;
        if (flyTo.t >= 1) { var fdone = flyTo.done; flyTo = null; if (fdone) fdone(); }
      } else if (!dragging && !reduceMotion) {
        // Zoomed in or focused on a sector: hold still so it can be read.
        var cruise = selected || exOpen || focusKey || zoomTo > 1.15 ? 0 : 0.1;
        rotY += velY * dt; velY += (cruise - velY) * (selected ? 0.2 : 0.02);
      }
      if (zoom !== zoomTo) { zoom += (zoomTo - zoom) * Math.min(1, (reduceMotion ? 1 : dt * 6)); if (Math.abs(zoomTo - zoom) < 0.002) zoom = zoomTo; }
      if (shiftX !== shiftTo) { shiftX += (shiftTo - shiftX) * Math.min(1, (reduceMotion ? 1 : dt * 6)); if (Math.abs(shiftTo - shiftX) < 0.5) shiftX = shiftTo; }
      lowres = dragging || !!flyTo || zoom !== zoomTo || shiftX !== shiftTo || pinching();
      if (Math.abs(zoom - zoomSent) > 0.04 || (zoom === zoomTo && zoomSent !== zoom)) {
        zoomSent = zoom;
        host.classList.toggle('is-zoomed', zoom > 1.15);
        var nearest = null, depth = -Infinity;
        if (etfMode && !memberMode && !replayMode && zoom >= 1.2) nodes.forEach(function (node) {
          var z = project(node.x, node.y, node.z, 1, 0, 0)[2];
          if (z > depth) { nearest = node.symbol; depth = z; }
        });
        document.dispatchEvent(new CustomEvent('cmd27:zoom', { detail: { zoom: zoom, goal: zoomTo, nearest: nearest } }));
      }
      ctx.clearRect(0, 0, W, H);
      // Bigger canvas, bigger globe: fill more of it once there is room.
      var R = Math.min(W, H) * (Math.min(W, H) > 420 ? 0.35 : 0.33);
      // With orbit chips around it, the globe also leaves a clear ring for
      // them sideways (narrow columns: iPad landscape, phones).
      if (useRegions) R = safeHalf ? Math.min(R, (safeHalf - 70) / 1.053) : Math.min(R, W * 0.30);
      // The tallest spike (×1.32) must stay inside the frame at the top.
      R = Math.min(R, (H * 0.47 - 16) / 1.22);
      R *= zoom;
      var cx = W / 2 + shiftX + pointer.x * 6, cy = H * 0.47 + pointer.y * 6;

      // Core glow
      var cg = ctx.createRadialGradient(cx - R * 0.3, cy - R * 0.35, R * 0.1, cx, cy, R * 1.25);
      cg.addColorStop(0, rgba(CYAN, 0.16));
      cg.addColorStop(0.6, rgba(VIOLET, 0.07));
      cg.addColorStop(1, rgba(CYAN, 0));
      ctx.fillStyle = cg;
      ctx.beginPath(); ctx.arc(cx, cy, R * 1.25, 0, 6.2832); ctx.fill();
      // Real Earth: coastlines + city lights texture, lit by the real sun.
      var nowD = new Date();
      var ss = subsolar(nowD); sunCam = toCam(geo(ss[0], ss[1]));
      // Tell the page where the light comes from (full-screen sky lights that side).
      if (useRegions && (!lastSunSent || time - lastSunSent > 1.5)) {
        lastSunSent = time;
        document.dispatchEvent(new CustomEvent('cmd27:sun', { detail: { x: sunCam[0], y: sunCam[1], z: sunCam[2] } }));
      }
      if (!sessionAt || time - sessionAt > 30) { refreshSessions(nowD); sessionAt = time || 0.001; }
      if (!drawEarth(cx, cy, R)) {
        var earthBg = ctx.createRadialGradient(cx - R * 0.28, cy - R * 0.3, R * 0.1, cx, cy, R);
        earthBg.addColorStop(0, 'rgba(10, 48, 72, 0.88)');
        earthBg.addColorStop(1, 'rgba(4, 16, 34, 0.92)');
        ctx.fillStyle = earthBg;
        ctx.beginPath(); ctx.arc(cx, cy, R, 0, 6.2832); ctx.fill();
      }
      // Atmosphere: soft cyan halo just outside the limb, then a crisp rim.
      var RS = R * EARTH_SIL;
      var atm = ctx.createRadialGradient(cx, cy, RS * 0.96, cx, cy, RS * 1.16);
      atm.addColorStop(0, rgba(CYAN, 0.55));
      atm.addColorStop(0.35, rgba(CYAN, 0.18));
      atm.addColorStop(1, rgba(CYAN, 0));
      ctx.fillStyle = atm;
      ctx.beginPath(); ctx.arc(cx, cy, RS * 1.16, 0, 6.2832); ctx.arc(cx, cy, RS * 0.985, 0, 6.2832, true); ctx.fill();
      ctx.save();
      ctx.strokeStyle = rgba(CYAN, 0.7);
      ctx.lineWidth = 1.6;
      ctx.shadowColor = rgba(CYAN, 0.95);
      ctx.shadowBlur = 18;
      ctx.beginPath(); ctx.arc(cx, cy, RS, 0, 6.2832); ctx.stroke();
      ctx.restore();

      // Wireframe: latitudes + meridians
      ctx.lineWidth = 0.8;
      var seg = 48;
      function strokePath(fn) {
        var prev = null;
        for (var i = 0; i <= seg; i++) {
          var p = fn(i / seg * 6.2832);
          var P = project(p[0], p[1], p[2], R, cx, cy);
          if (prev) {
            var depth = (prev[2] + P[2]) / 2;
            ctx.strokeStyle = rgba(CYAN, depth > 0 ? 0.13 : 0.0);
            ctx.beginPath(); ctx.moveTo(prev[0], prev[1]); ctx.lineTo(P[0], P[1]); ctx.stroke();
          }
          prev = P;
        }
      }
      for (var la = -3; la <= 3; la++) {
        var phi = la * Math.PI / 8, yy = Math.sin(phi), rr = Math.cos(phi);
        strokePath(function (t) { return [Math.cos(t) * rr, yy, Math.sin(t) * rr]; });
      }
      for (var mo = 0; mo < 8; mo++) {
        var lon = mo * Math.PI / 8;
        strokePath(function (t) { return [Math.cos(t) * Math.cos(lon), Math.sin(t), Math.cos(t) * Math.sin(lon)]; });
      }

      // Command Center: decorations stay quiet so the Earth, signs and chips lead.
      var calmK = useRegions ? 0.45 : 1;
      if (zoom < 1.25) {
      // Tilted orbit ring with a travelling beacon
      var ringTilt = 0.42, beacon = (time * 0.6) % 6.2832, prevR = null;
      ctx.lineWidth = 1.2;
      for (var s = 0; s <= 72; s++) {
        var t = s / 72 * 6.2832;
        var rx = Math.cos(t) * 1.32, rz = Math.sin(t) * 1.32;
        var ry = rz * Math.sin(ringTilt); rz = rz * Math.cos(ringTilt);
        var P = project(rx, ry, rz, R, cx, cy);
        if (prevR) {
          ctx.strokeStyle = rgba(GOLD, (P[2] > 0 ? 0.45 : 0.12) * calmK);
          ctx.beginPath(); ctx.moveTo(prevR[0], prevR[1]); ctx.lineTo(P[0], P[1]); ctx.stroke();
        }
        prevR = P;
      }
      var bz = Math.sin(beacon) * 1.32;
      var B = project(Math.cos(beacon) * 1.32, bz * Math.sin(ringTilt), bz * Math.cos(ringTilt), R, cx, cy);
      ctx.fillStyle = rgba(GOLD, 0.95);
      ctx.shadowColor = rgba(GOLD, 0.9); ctx.shadowBlur = 14;
      ctx.beginPath(); ctx.arc(B[0], B[1], 2.6 * B[3], 0, 6.2832); ctx.fill();
      ctx.shadowBlur = 0;
      // Second glowing cyan/emerald orbital ring
      var ringTilt2 = -0.52, beacon2 = (-time * 0.45 + 2.1) % 6.2832, prevR2 = null;
      ctx.lineWidth = 1.4;
      for (var s2 = 0; s2 <= 72; s2++) {
        var t2 = s2 / 72 * 6.2832;
        var rx2 = Math.cos(t2) * 1.44, rz2 = Math.sin(t2) * 1.44;
        var ry2 = rz2 * Math.sin(ringTilt2); rz2 = rz2 * Math.cos(ringTilt2);
        var P2 = project(rx2, ry2, rz2, R, cx, cy);
        if (prevR2) {
          ctx.strokeStyle = rgba(P2[2] > 0 ? CYAN : POS, (P2[2] > 0 ? 0.62 : 0.16) * calmK);
          ctx.shadowColor = rgba(CYAN, 0.8);
          ctx.shadowBlur = P2[2] > 0 && !useRegions ? 10 : 0;
          ctx.beginPath(); ctx.moveTo(prevR2[0], prevR2[1]); ctx.lineTo(P2[0], P2[1]); ctx.stroke();
        }
        prevR2 = P2;
      }
      ctx.shadowBlur = 0;
      var bz2 = Math.sin(beacon2) * 1.44;
      var B2 = project(Math.cos(beacon2) * 1.44, bz2 * Math.sin(ringTilt2), bz2 * Math.cos(ringTilt2), R, cx, cy);
      ctx.fillStyle = rgba(POS, 0.95);
      ctx.shadowColor = rgba(CYAN, 0.95); ctx.shadowBlur = 16;
      ctx.beginPath(); ctx.arc(B2[0], B2[1], 2.8 * B2[3], 0, 6.2832); ctx.fill();
      ctx.shadowBlur = 0;
       
      // Holographic HUD ring: slow-turning ticks and arc segments.
      var RSo = R * EARTH_SIL, hr = RSo * 1.13, spin = reduceMotion ? 0 : time * 0.12;
      ctx.save();
      ctx.lineWidth = 1;
      for (var tk = 0; tk < 120; tk++) {
        var ang = spin + tk / 120 * 6.2832, long = tk % 10 === 0;
        var r0 = hr - (long ? 7 : 3), r1 = hr + (long ? 2 : 0);
        ctx.strokeStyle = rgba(CYAN, (long ? 0.55 : 0.22) * calmK);
        ctx.beginPath(); ctx.moveTo(cx + Math.cos(ang) * r0, cy + Math.sin(ang) * r0); ctx.lineTo(cx + Math.cos(ang) * r1, cy + Math.sin(ang) * r1); ctx.stroke();
      }
      ctx.lineWidth = 2;
      ctx.shadowColor = rgba(CYAN, 0.9); ctx.shadowBlur = 10;
      [[0.1, 0.9], [1.6, 2.2], [3.3, 4.4], [5.0, 5.5]].forEach(function (seg, i) {
        ctx.strokeStyle = rgba(i % 2 ? POS : CYAN, 0.7 * calmK);
        ctx.beginPath(); ctx.arc(cx, cy, hr + 6, -spin * 1.6 + seg[0], -spin * 1.6 + seg[1]); ctx.stroke();
      });
      ctx.shadowBlur = 0;
      ctx.restore();

      }
      // Follow the Sun: the trading day's relay. Each arc carries the source
      // market's index move (green up / red down, thicker = bigger move) to
      // the next market to open. Flowing = the destination is trading on that
      // news now; slow dots = the baton is waiting for the next bell.
      var relayFlow = 0, relayLabels = [];
      if (!replayMode && RELAY.length && Object.keys(MK).length) {
        ctx.save();
        var tNow = nowSec();
        for (var ri = 0; ri < RELAY.length; ri++) {
          var ra = exch(RELAY[ri][0]), rb = exch(RELAY[ri][1]);
          var sa = exState(RELAY[ri][0]), sb = exState(RELAY[ri][1]);
          if (!ra || !rb || !sa || !sb) continue;
          var q = IDX[RELAY[ri][0]], chgR = q ? q.change_pct : null;
          var srcFresh = ra.live || ((sa.last_close_at || 0) > (sb.last_close_at || 0));
          var mode = !srcFresh ? 'idle' : (rb.live ? 'flow' : (sb.opens_at && sb.opens_at - tNow < 12 * 3600 ? 'queued' : 'idle'));
          var colR = chgR == null ? CYAN : (chgR > 0.05 ? POS : (chgR < -0.05 ? NEG : FLAT));
          var magR = chgR == null ? 0.2 : Math.min(Math.abs(chgR) / 2, 1);
          var aBase = mode === 'flow' ? 0.7 : (mode === 'queued' ? 0.42 : 0.16);
          var prevR3 = null, segsR = 40, midR = null;
          ctx.lineWidth = mode === 'flow' ? 1.4 + magR * 2.2 : (mode === 'queued' ? 1.2 : 0.8);
          if (mode === 'flow') { ctx.shadowColor = rgba(colR, 0.9); ctx.shadowBlur = useRegions ? 6 : 10; }
          for (var sr = 0; sr <= segsR; sr++) {
            var PaR = arcPoint(ra.v, rb.v, sr / segsR, 0.32), QR = project(PaR[0], PaR[1], PaR[2], R, cx, cy);
            if (sr === segsR / 2) midR = QR;
            if (prevR3) {
              var visR = (prevR3[2] + QR[2]) / 2;
              if (visR > -0.05) {
                ctx.strokeStyle = rgba(mode === 'idle' ? CYAN : colR, aBase * Math.min(1, 0.4 + visR) * calmK * 1.6);
                ctx.beginPath(); ctx.moveTo(prevR3[0], prevR3[1]); ctx.lineTo(QR[0], QR[1]); ctx.stroke();
              }
            }
            prevR3 = QR;
          }
          ctx.shadowBlur = 0;
          if (mode !== 'idle') {
            // Pulses run source → destination: fast and many while flowing.
            var nP = mode === 'flow' ? 3 : 1, spd = mode === 'flow' ? 0.18 + magR * 0.22 : 0.06;
            for (var pr2 = 0; pr2 < nP; pr2++) {
              var ptR = ((reduceMotion ? 0.5 : time * spd) + pr2 / nP + ri * 0.13) % 1;
              var PpR = arcPoint(ra.v, rb.v, ptR, 0.32), QpR = project(PpR[0], PpR[1], PpR[2], R, cx, cy);
              if (QpR[2] < 0) continue;
              ctx.fillStyle = rgba(colR, mode === 'flow' ? 0.95 : 0.6);
              ctx.shadowColor = rgba(colR, 1); ctx.shadowBlur = mode === 'flow' ? 12 : 6;
              ctx.beginPath(); ctx.arc(QpR[0], QpR[1], (mode === 'flow' ? 2.4 + magR * 1.4 : 1.8) * QpR[3], 0, 6.2832); ctx.fill();
            }
            ctx.shadowBlur = 0;
            if (mode === 'flow') relayFlow++;
            if (midR && midR[2] > 0.35 && chgR != null) relayLabels.push({ p: midR, txt: RELAY[ri][0] + ' ' + pctTxt(chgR) + ' → ' + RELAY[ri][1], col: colR, flow: mode === 'flow' });
          }
        }
        ctx.restore();
      }
      // No server relay (login page, feed down): the old decorative arcs.
      if (!RELAY.length || !Object.keys(MK).length) {
      ctx.save();
      for (var ai = 0; ai < ARCS.length; ai++) {
        var ea = exch(ARCS[ai][0]), eb = exch(ARCS[ai][1]);
        var liveArc = ea.live || eb.live, prevA = null, segs = 36;
        ctx.lineWidth = liveArc ? 1.6 : 1;
        for (var si = 0; si <= segs; si++) {
          var Pa = arcPoint(ea.v, eb.v, si / segs, 0.32);
          var Q = project(Pa[0], Pa[1], Pa[2], R, cx, cy);
          if (prevA) {
            var vis = (prevA[2] + Q[2]) / 2;
            // Hidden behind the globe? skip (the limb sits around z≈0.3 of the radius in this view).
            if (vis > -0.05) {
              ctx.strokeStyle = rgba(liveArc ? POS : CYAN, (liveArc ? 0.55 : 0.28) * Math.min(1, 0.4 + vis) * calmK);
              ctx.beginPath(); ctx.moveTo(prevA[0], prevA[1]); ctx.lineTo(Q[0], Q[1]); ctx.stroke();
            }
          }
          prevA = Q;
        }
        // Pulses
        for (var pk = 0; pk < 2; pk++) {
          var pt = ((reduceMotion ? 0.5 : time * 0.22) + ai * 0.37 + pk * 0.5) % 1;
          var Pp = arcPoint(ea.v, eb.v, pt, 0.32), Qp = project(Pp[0], Pp[1], Pp[2], R, cx, cy);
          if (Qp[2] < 0) continue;
          ctx.fillStyle = rgba(liveArc ? POS : CYAN, useRegions ? 0.6 : 0.95);
          ctx.shadowColor = rgba(liveArc ? POS : CYAN, 1); ctx.shadowBlur = useRegions ? 6 : 12;
          ctx.beginPath(); ctx.arc(Qp[0], Qp[1], 2.2 * Qp[3], 0, 6.2832); ctx.fill();
        }
        ctx.shadowBlur = 0;
      }
      ctx.restore();
      }
      var lgR = document.getElementById('cmd27-legend');
      if (lgR && (relayFlow > 0) !== lgR.classList.contains('has-relay')) lgR.classList.toggle('has-relay', relayFlow > 0);
      // Orbit chips are obstacles: tags and names steer around them.
      var tagBoxes = useRegions && zoom < 1.2 ? chipRects.slice() : [];
      tagBoxes = tagBoxes.concat(ctlRects);   // view switch, legend, zoom buttons
      sectorHits = [];
      function boxFree(b) {
        for (var q = 0; q < tagBoxes.length; q++) { var o = tagBoxes[q]; if (b[0] < o[2] && b[2] > o[0] && b[1] < o[3] && b[3] > o[1]) return false; }
        return true;
      }
      // Overview (whole globe): sector tabs only — no pins (see the pin loop).
      var overview = useRegions && zoom < 1.2 && !focusKey && !memberMode;
      // Sector territories: a faint tint on the land + a sign (drawn last, on top).
      var signQueue = [];
      if (useRegions && nodes.length) {
        var stats = {};
        nodes.forEach(function (nd) {
          if (!nd.region) return;
          var st = stats[nd.region] = stats[nd.region] || { n: 0, sum: 0, k: 0, w: 0, up: 0, dn: 0, best: null, worst: null, flag: false };
          if (!replayMode && flagged[nd.symbol]) st.flag = true;
          if (nd.chg != null && !/VIX/.test(String(nd.symbol).toUpperCase())) {
            if (!st.best || nd.chg > st.best.chg) st.best = nd;
            if (!st.worst || nd.chg < st.worst.chg) st.worst = nd;
          }
          if (nd.chg != null) { if (nd.chg > 0.05) st.up++; else if (nd.chg < -0.05) st.dn++; }
          if (nd.session) st.x = (st.x || 0) + 1;
          st.n++; if (pMode && nd.weight != null) st.w += Number(nd.weight);
          // VIX moves opposite to stocks, so it stays a pin but not part of the average.
          if (nd.chg != null && !/VIX/.test(String(nd.symbol).toUpperCase())) { st.sum += Number(nd.chg); st.k++; }
        });
        var maxN = 1; Object.keys(stats).forEach(function (q) { maxN = Math.max(maxN, stats[q].n); });
        Object.keys(stats).forEach(function (k) {
          var rg = REGIONS[k], st = stats[k], avg = st.k ? st.sum / st.k : null;
          var colT = avg == null ? CYAN : (avg > 0.05 ? POS : (avg < -0.05 ? NEG : FLAT));
          var cen = geo(rg.lat, rg.lon), C = project(cen[0], cen[1], cen[2], R, cx, cy);
          var isFocus = focusKey === k, dimT = focusKey && !isFocus ? 0.3 : 1;
          var heat = avg == null ? 0.3 : Math.min(Math.abs(avg) / 3, 1);
          var mine2 = nodes.filter(function (nd) { return nd.region === k && nd.cell; });
          var shown = [];
          mine2.forEach(function (nd) {
            var P0 = project(nd.x, nd.y, nd.z, R, cx, cy); if (P0[2] < 0.22) return;
            shown.push(nd.cell.map(function (v) { return project(v[0], v[1], v[2], R, cx, cy); }).concat([nd]));
          });
          if (shown.length) {
            ctx.save();
            ctx.beginPath(); ctx.arc(cx, cy, R * EARTH_SIL, 0, 6.2832); ctx.clip();
            ctx.beginPath();
            shown.forEach(function (ring) { for (var q = 0; q < CELL_N; q++) { if (q) ctx.lineTo(ring[q][0], ring[q][1]); else ctx.moveTo(ring[q][0], ring[q][1]); } ctx.closePath(); });
            // A faint tint marks the sector's land: no per-pin rings. Only the
            // sector you flew to gets an outline.
            ctx.fillStyle = rgba(colT, isFocus ? 0.13 : (0.035 + 0.045 * heat) * dimT); ctx.fill('nonzero');
            if (!isFocus) { ctx.restore(); shown = null; }
          }
          if (shown && shown.length) {
            ctx.lineWidth = 1.6;
            ctx.shadowColor = rgba(colT, 0.9); ctx.shadowBlur = 10;
            ctx.strokeStyle = rgba(colT, 0.8);
            ctx.beginPath();
            shown.forEach(function (ring) {
              var nd = ring[CELL_N];
              for (var q = 0; q < CELL_N; q++) {
                var q2 = (q + 1) % CELL_N;
                if (nd.outer[q] && nd.outer[q2] && ring[q][2] > 0.3 && ring[q2][2] > 0.3) { ctx.moveTo(ring[q][0], ring[q][1]); ctx.lineTo(ring[q2][0], ring[q2][1]); }
              }
            });
            ctx.stroke();
            ctx.restore();
          }
          // Sector sign: a holographic plate on a light beam rising from the
          // sector's land — name, today's move, and how many stocks are up vs
          // down (breadth bar). Tap it to fly there.
          if (C[2] > 0.34) {
            var small = W <= 520 || (!isFocus && !overview), more = overview ? 0 : (lastHidden[k] || 0);
            // Bigger sector → bigger tab (Tech's 25 stocks vs Energy's 1).
            var big = isFocus ? 1.12 : (overview ? 0.86 + 0.3 * Math.sqrt(st.n / maxN) : 1);
            var line3 = '';
            if (!small && !pMode && st.best && st.worst && st.best !== st.worst)
              line3 = '▲ ' + st.best.symbol + ' ' + (st.best.chg >= 0 ? '+' : '') + st.best.chg.toFixed(1) + '%   ▼ ' + st.worst.symbol + ' ' + (st.worst.chg >= 0 ? '+' : '') + st.worst.chg.toFixed(1) + '%';
            var lift = project(cen[0] * 1.2, cen[1] * 1.2, cen[2] * 1.2, R, cx, cy);
            var sectorETF = etfMode && !memberMode && st.n === 1 && nodeFor(rg.code);
            var name = sectorETF ? rg.code + ' · ' + rg.name : rg.name;
            var pctT = avg == null ? '—' : (st.x && !etfMode ? '24H ' : '') + (avg >= 0 ? '+' : '') + avg.toFixed(2) + '%';
            var sub = small ? '' : pMode ? ('YOU ' + (st.w >= 10 ? st.w.toFixed(0) : st.w.toFixed(1)) + '%  ·  ' + st.n + (st.n === 1 ? ' holding' : ' holdings'))
              : ('▲' + st.up + '  ▼' + st.dn + '  ·  ' + st.n + (st.n === 1 ? ' stock' : ' stocks') + (more ? '  ·  +' + more + ' hidden' : ''));
            if (etfMode && !memberMode) sub = small ? '' : st.n + (st.n === 1 ? ' ETF' : ' ETFs');
            var f1 = Math.round((small ? (W <= 520 ? 10.5 : 11.5) : 13) * big), f2 = Math.round((small ? 9 : 10.5) * big);
            ctx.textBaseline = 'middle';
            var hasLS = 'letterSpacing' in ctx;
            ctx.font = '800 ' + f1 + 'px "IBM Plex Mono", ui-monospace, monospace';
            if (hasLS) ctx.letterSpacing = small ? '0.5px' : '1.2px';
            var wName = ctx.measureText(name).width;
            if (hasLS) ctx.letterSpacing = '0px';
            var wPct = ctx.measureText(pctT).width;
            if (small && sectorETF && wName + wPct + 36 > W * 0.75) {
              name = rg.code;
              wName = ctx.measureText(name).width + 3;
            }
            ctx.font = '600 ' + f2 + 'px "IBM Plex Mono", ui-monospace, monospace';
            var wSub = Math.max(ctx.measureText(sub).width, line3 ? ctx.measureText(line3).width : 0);
            var padX = small ? 9 : 12, ph2 = small ? (W <= 520 ? 22 : 25) : (line3 ? 57 : 44) * big;
            var chev = !isFocus && W > 520 ? 14 : 0;   // "›" = tap to open the sector
            var bw2 = Math.max(wName + wPct + padX * 2 + 12, wSub + padX * 2) + 6 + chev;
            // Try above the land first, then nudge sideways / below if taken.
            var cands = [[0, 0], [-bw2 * 0.55, 0], [bw2 * 0.55, 0], [0, -ph2 * 0.8], [0, ph2 + 26], [-bw2 * 0.55, ph2 + 26], [bw2 * 0.55, ph2 + 26]];
            var bx, by, box = null;
            for (var ci = 0; ci < cands.length && !box; ci++) {
              var xlo = safeHalf ? W / 2 - safeHalf + 4 : 4, xhi = safeHalf ? W / 2 + safeHalf - 4 - bw2 : W - 4 - bw2;
              var x0 = Math.max(xlo, Math.min(xhi, lift[0] - bw2 / 2 + cands[ci][0]));
              var y0 = Math.max(4, Math.min(H - 4 - ph2, lift[1] - ph2 - 6 + cands[ci][1]));
              var b0 = [x0, y0, x0 + bw2, y0 + ph2];
              if (boxFree(b0)) { box = b0; bx = x0; by = y0; }
            }
            if (!box) return;
            tagBoxes.push(box);
            sectorHits.push({ key: k, box: box });
            ctx.save(); ctx.globalAlpha = dimT;
            // Beam from the land up to the sign + a glowing footprint.
            var pulse = reduceMotion ? 0.5 : (Math.sin(time * 2.2 + k.length) + 1) / 2;
            var bg = ctx.createLinearGradient(C[0], C[1], bx + bw2 / 2, by + ph2 / 2);
            bg.addColorStop(0, rgba(colT, 0.9)); bg.addColorStop(1, rgba(colT, 0.15));
            ctx.strokeStyle = bg; ctx.lineWidth = isFocus ? 2.4 : 1.6;
            ctx.shadowColor = rgba(colT, 0.9); ctx.shadowBlur = 8;
            var bxC = Math.max(bx + 12, Math.min(bx + bw2 - 12, C[0])), byC = by + ph2 < C[1] ? by + ph2 : by;
            ctx.beginPath(); ctx.moveTo(C[0], C[1]); ctx.lineTo(bxC, byC); ctx.stroke();
            ctx.lineWidth = 1.4; ctx.strokeStyle = rgba(colT, 0.35 + 0.4 * (1 - pulse));
            ctx.beginPath(); ctx.ellipse(C[0], C[1], (5 + pulse * 9) * C[3], (3 + pulse * 5) * C[3], 0, 0, 6.2832); ctx.stroke();
            ctx.fillStyle = rgba(colT, 1);
            ctx.beginPath(); ctx.arc(C[0], C[1], 2.4 * C[3], 0, 6.2832); ctx.fill();
            ctx.restore();
            signQueue.push(function () {
            ctx.save();
            ctx.globalAlpha = dimT;
            // Glass plate.
            ctx.fillStyle = 'rgba(5,12,26,0.97)'; ctx.shadowColor = rgba(colT, isFocus ? 0.95 : 0.6); ctx.shadowBlur = isFocus ? 22 : 14;
            ctx.beginPath();
            if (ctx.roundRect) ctx.roundRect(bx, by, bw2, ph2, 9); else ctx.rect(bx, by, bw2, ph2);
            ctx.fill(); ctx.shadowBlur = 0;
            var g2 = ctx.createLinearGradient(0, by, 0, by + ph2);
            g2.addColorStop(0, rgba(colT, 0.04)); g2.addColorStop(1, rgba(colT, 0.2));
            ctx.fillStyle = g2; ctx.fill();
            ctx.strokeStyle = rgba(colT, isFocus ? 1 : 0.75); ctx.lineWidth = isFocus ? 1.6 : 1.1; ctx.stroke();
            if (st.flag) {   // an alert hit / buy zone inside: gold pulse on the tab
              var gp = reduceMotion ? 0.6 : (Math.sin(time * 3) + 1) / 2;
              ctx.save(); ctx.strokeStyle = rgba(ALERT_GOLD, 0.5 + 0.5 * gp); ctx.lineWidth = 2;
              ctx.shadowColor = rgba(ALERT_GOLD, 0.9); ctx.shadowBlur = 8 + 10 * gp;
              ctx.beginPath(); if (ctx.roundRect) ctx.roundRect(bx - 3, by - 3, bw2 + 6, ph2 + 6, 11); else ctx.rect(bx - 3, by - 3, bw2 + 6, ph2 + 6);
              ctx.stroke(); ctx.restore();
            }
            // Top accent + glint.
            ctx.fillStyle = rgba(colT, 0.95);
            ctx.fillRect(bx + 10, by, bw2 - 20, 2);
            if (!reduceMotion) {
              var gx = bx + ((time * 40 + k.length * 37) % (bw2 + 60)) - 30;
              var gl = ctx.createLinearGradient(gx - 18, 0, gx + 18, 0);
              gl.addColorStop(0, 'rgba(255,255,255,0)'); gl.addColorStop(0.5, 'rgba(255,255,255,0.10)'); gl.addColorStop(1, 'rgba(255,255,255,0)');
              ctx.save(); ctx.beginPath(); if (ctx.roundRect) ctx.roundRect(bx, by, bw2, ph2, 9); else ctx.rect(bx, by, bw2, ph2); ctx.clip();
              ctx.fillStyle = gl; ctx.fillRect(gx - 18, by, 36, ph2); ctx.restore();
            }
            // Row 1: NAME ........ ±x.xx%
            var r1 = small ? by + ph2 / 2 + 0.5 : by + 15 * big;
            ctx.font = '800 ' + f1 + 'px "IBM Plex Mono", ui-monospace, monospace';
            if (hasLS) ctx.letterSpacing = small ? '0.5px' : '1.2px';
            ctx.fillStyle = 'rgba(240,246,255,0.98)'; ctx.shadowColor = rgba(colT, 0.8); ctx.shadowBlur = 6;
            ctx.fillText(name, bx + padX, r1);
            if (hasLS) ctx.letterSpacing = '0px';
            ctx.fillStyle = rgba(colT, 1); ctx.textAlign = 'right';
            ctx.fillText(pctT, bx + bw2 - padX - chev, r1);
            if (chev) { ctx.fillStyle = 'rgba(200,215,240,0.75)'; ctx.fillText('›', bx + bw2 - padX + 2, r1 - 0.5); }
            ctx.textAlign = 'left'; ctx.shadowBlur = 0;
            // Row 2: breadth / allocation.
            ctx.font = '600 ' + f2 + 'px "IBM Plex Mono", ui-monospace, monospace';
            var r2 = by + 29 * big;
            if (small) { /* phones: one line */ }
            else if (pMode) { ctx.fillStyle = 'rgba(255,227,161,0.95)'; ctx.fillText(sub, bx + padX, r2); }
            else {
              // ▲ up in green, ▼ down in red, the rest muted.
              var pieces = [['▲' + st.up, POS], ['  ▼' + st.dn, NEG], [sub.slice(('▲' + st.up + '  ▼' + st.dn).length), null]], xx = bx + padX;
              pieces.forEach(function (pc) {
                ctx.fillStyle = pc[1] ? rgba(pc[1], 1) : 'rgba(200,215,240,0.92)';
                ctx.fillText(pc[0], xx, r2); xx += ctx.measureText(pc[0]).width;
              });
            }
            if (line3) {
              var r3 = by + 43 * big, segs3 = line3.split('   '), x3 = bx + padX;
              ctx.font = '700 ' + f2 + 'px "IBM Plex Mono", ui-monospace, monospace';
              segs3.forEach(function (sg, si3) {
                ctx.fillStyle = rgba(si3 === 0 ? POS : NEG, 0.95);
                ctx.fillText(sg, x3, r3); x3 += ctx.measureText(sg + '   ').width;
              });
            }
            // Breadth bar along the bottom edge: green share = stocks up.
            if (!small && st.up + st.dn > 0) {
              var bl = bx + padX, bwid = bw2 - padX * 2, byb = by + ph2 - 6, upW = bwid * st.up / (st.up + st.dn);
              ctx.fillStyle = 'rgba(255,255,255,0.08)'; ctx.fillRect(bl, byb, bwid, 2.5);
              ctx.fillStyle = rgba(POS, 0.95); ctx.fillRect(bl, byb, upW, 2.5);
              ctx.fillStyle = rgba(NEG, 0.95); ctx.fillRect(bl + upW, byb, bwid - upW, 2.5);
            }
            ctx.restore();
            });
          }
        });
      }

      // Exchange beacons + tags (near side only). Green = trading, cyan =
      // lunch break or opening within 3h, gold = holiday, dim = closed.
      // Every visible beacon is tappable (exHits) for its pulse panel.
      ctx.save();
      ctx.font = '700 ' + (W > 520 ? 10 : 9) + 'px "IBM Plex Mono", ui-monospace, monospace';
      ctx.textBaseline = 'middle';
      exHits = [];
      for (var ei = 0; !replayMode && ei < EXCH.length; ei++) {
        var ex = EXCH[ei], Pe = project(ex.v[0], ex.v[1], ex.v[2], R, cx, cy);
        if (Pe[2] < 0.3) continue;
        var stE = exState(ex.name), statusE = ex.live ? 'open' : (stE ? stE.status : 'closed');
        var soon = stE && !ex.live && statusE !== 'holiday' && stE.opens_at && stE.opens_at - nowSec() < 3 * 3600;
        var colE = ex.live ? POS : (statusE === 'holiday' ? ALERT_GOLD : (statusE === 'lunch' || soon ? CYAN : GOLD));
        var quiet = !ex.live && statusE !== 'lunch' && !soon;   // closed for a while: no ripple
        var ph = reduceMotion ? 0.5 : (time * (ex.live ? 0.8 : 0.5) + ei * 0.13) % 1;
        var isEx = exOpen === ex.name;
        if (!quiet || isEx) {
          ctx.strokeStyle = rgba(colE, (1 - ph) * 0.8); ctx.lineWidth = 1.5;
          ctx.beginPath(); ctx.arc(Pe[0], Pe[1], (4 + ph * 14) * Pe[3], 0, 6.2832); ctx.stroke();
        }
        ctx.fillStyle = rgba(colE, quiet ? 0.55 : 1); ctx.shadowColor = rgba(colE, 1); ctx.shadowBlur = quiet ? 4 : 12;
        ctx.beginPath(); ctx.arc(Pe[0], Pe[1], (isEx ? 3.6 : 2.6) * Pe[3], 0, 6.2832); ctx.fill();
        ctx.shadowBlur = 0;
        if (isEx) {
          ctx.strokeStyle = rgba(colE, 0.95); ctx.lineWidth = 1.5;
          ctx.beginPath(); ctx.arc(Pe[0], Pe[1], 9 + Math.sin(time * 4) * 1.5, 0, 6.2832); ctx.stroke();
        }
        var hitE = { code: ex.name, x: Pe[0], y: Pe[1], box: null };
        exHits.push(hitE);
        var tag = exTag(ex);
        if (tag || isEx) {
          tag = tag || ex.name;
          var tw2 = ctx.measureText(tag).width;
          var tx2 = Pe[0] + 8, ty2 = Pe[1] - 10;
          if (!boxFree([tx2 - 4, ty2 - 8, tx2 + tw2 + 4, ty2 + 8])) { ty2 = Pe[1] + 12; if (!boxFree([tx2 - 4, ty2 - 8, tx2 + tw2 + 4, ty2 + 8]) && !isEx) continue; }
          hitE.box = [tx2 - 4, ty2 - 8, tx2 + tw2 + 4, ty2 + 8];
          tagBoxes.push(hitE.box);
          ctx.fillStyle = 'rgba(3,10,22,0.78)';
          ctx.strokeStyle = rgba(colE, 0.6); ctx.lineWidth = 1;
          ctx.beginPath();
          if (ctx.roundRect) ctx.roundRect(tx2 - 4, ty2 - 8, tw2 + 8, 16, 5); else ctx.rect(tx2 - 4, ty2 - 8, tw2 + 8, 16);
          ctx.fill(); ctx.stroke();
          ctx.fillStyle = rgba(colE, 1);
          ctx.fillText(tag, tx2, ty2);
        }
      }
      // Relay labels at the arcs' crests: "LSE +0.42% →" where there is room.
      ctx.font = '700 ' + (W > 520 ? 9.5 : 8.5) + 'px "IBM Plex Mono", ui-monospace, monospace';
      relayLabels.sort(function (a, b) { return (b.flow ? 1 : 0) - (a.flow ? 1 : 0); });
      for (var rl = 0, shownRL = 0; rl < relayLabels.length && shownRL < (W > 520 ? 3 : 1); rl++) {
        var lb = relayLabels[rl], twl = ctx.measureText(lb.txt).width;
        var bxl = [lb.p[0] - twl / 2 - 5, lb.p[1] - 18, lb.p[0] + twl / 2 + 5, lb.p[1] - 4];
        if (!boxFree(bxl)) continue;
        tagBoxes.push(bxl); shownRL++;
        ctx.fillStyle = 'rgba(3,10,22,0.82)'; ctx.strokeStyle = rgba(lb.col, 0.7); ctx.lineWidth = 1;
        ctx.beginPath(); if (ctx.roundRect) ctx.roundRect(bxl[0], bxl[1], bxl[2] - bxl[0], 14, 5); else ctx.rect(bxl[0], bxl[1], bxl[2] - bxl[0], 14);
        ctx.fill(); ctx.stroke();
        ctx.fillStyle = rgba(lb.col, 1); ctx.fillText(lb.txt, bxl[0] + 5, bxl[1] + 7.5);
      }
      ctx.restore();

      if (waves.length) waves = waves.filter(function (wv) { return time - wv.t0 < 3.4; });
      // Calm view (whole globe, no sector focused): only pins that matter get
      // a name — starred, alert/buy zone, earnings, and each sector's biggest
      // mover. Zoom in or fly to a sector to see every name there.
      var topMove = {};
      if (useRegions) nodes.forEach(function (q) {
        if (q.chg == null || !q.region) return;
        var cur = topMove[q.region];
        if (!cur || Math.abs(q.chg) > Math.abs(cur.chg)) topMove[q.region] = q;
      });
      var drawn = [], maxW = 0;
      if (pMode) nodes.forEach(function (q) { if (q.weight > maxW) maxW = q.weight; });
      // Overview (whole globe): sector tabs only — no pins. A focused sector's
      // pins rise out of the land; zooming in by hand shows every pin.
      for (var n = 0; n < nodes.length; n++) {
        var nd = nodes[n];
        var grow = 1;
        if (useRegions) {
          if (nd.symbol !== selected) {
            if (overview) continue;
            if (focusKey && nd.region !== focusKey) continue;
          }
          if (focusKey && nd.region === focusKey && nd.rise != null)
            grow = reduceMotion ? 1 : Math.max(0, Math.min(1, (time - focusT0 - 0.35 - nd.rise * 0.045) / 0.45));
          if (grow <= 0) continue;
        }
        // Market: spike = size of today's move. Portfolio: spike = $ size of the position.
        var mag = pMode ? (maxW > 0 && nd.weight > 0 ? Math.sqrt(nd.weight / maxW) : 0.1)
          : (nd.chg == null ? 0 : Math.min(Math.abs(nd.chg), 6) / 6);
        var col = nd.chg == null ? FLAT : (nd.chg > 0 ? POS : (nd.chg < 0 ? NEG : FLAT));
        var base = project(nd.x, nd.y, nd.z, R, cx, cy);
        var k = 1 + (0.03 + mag * (pMode ? 0.16 : 0.1)) * grow;
        var tip = project(nd.x * k, nd.y * k, nd.z * k, R, cx, cy);
        drawn.push([base, tip, nd, col, mag, grow]);
      }
      drawn.sort(function (a, b) { return a[1][2] - b[1][2]; });
      var labelSet = null, sceneOn = useRegions && document.documentElement.classList.contains('cc-scene');
      if (!sceneOn && drawn.length > 16) {
        labelSet = {};
        drawn.filter(function (it) { return it[1][2] > 0.15 && it[2].chg != null; })
          .sort(function (a, b) { return Math.abs(b[2].chg) - Math.abs(a[2].chg); })
          .slice(0, W > 520 ? 18 : 12)
          .forEach(function (it) { labelSet[it[2].symbol] = 1; });
      }
      hits = [];
      var cands = [];
      for (var d = 0; d < drawn.length; d++) {
        var it = drawn[d], front = it[1][2] > -0.1, A = front ? 1 : 0.25;
        // Pins rolling over the edge fade out instead of fanning long spikes.
        // (the visible edge of the Earth sits at depth ≈ 0.31 in this projection)
        A *= Math.max(0.06, Math.min(1, (it[0][2] - 0.25) / 0.3));
        if (it[5] != null) A *= it[5];   // rising pins fade in
        var isSel = selected === it[2].symbol, isHov = hovered === it[2].symbol;
        if (selected && !isSel) A *= 0.45;
        if (focusKey && it[2].region !== focusKey) A *= 0.35;
        if (front && it[0][2] > 0.3) hits.push({ symbol: it[2].symbol, x: it[1][0], y: it[1][1] });
        it[2].flash = Math.max(0, it[2].flash - dt * 0.6);
        // Tower: footprint ring on the surface, glowing shaft, bright cap.
        if (sceneOn && front) {
          ctx.strokeStyle = rgba(it[3], 0.45 * A); ctx.lineWidth = 1;
          ctx.beginPath(); ctx.ellipse(it[0][0], it[0][1], 3.2 * it[0][3] * Math.min(zoom, 2.2), 1.6 * it[0][3] * Math.min(zoom, 2.2), 0, 0, 6.2832); ctx.stroke();
          ctx.strokeStyle = rgba(it[3], 0.22 * A); ctx.lineWidth = 4 + Math.min(zoom - 1, 1.5) * 2;
          ctx.beginPath(); ctx.moveTo(it[0][0], it[0][1]); ctx.lineTo(it[1][0], it[1][1]); ctx.stroke();
          ctx.strokeStyle = rgba(it[3], 0.9 * A); ctx.lineWidth = 1.3 + Math.min(zoom - 1, 1.5) * 0.6;
        } else {
          ctx.strokeStyle = rgba(it[3], 0.75 * A); ctx.lineWidth = 1.4;
        }
        ctx.beginPath(); ctx.moveTo(it[0][0], it[0][1]); ctx.lineTo(it[1][0], it[1][1]); ctx.stroke();
        var rad = (2 + it[4] * (pMode ? 4.5 : 2.5)) * it[1][3] * (sceneOn ? Math.min(1 + (zoom - 1) * 0.5, 1.8) : 1);
        ctx.fillStyle = rgba(it[3], A);
        ctx.shadowColor = rgba(it[3], 0.9 * A); ctx.shadowBlur = front ? 10 + it[2].flash * 20 : 0;
        ctx.beginPath(); ctx.arc(it[1][0], it[1][1], rad * (isSel || isHov ? 1.8 : 1), 0, 6.2832); ctx.fill();
        ctx.shadowBlur = 0;
        if (sceneOn && (starred[it[2].symbol] || chipSet[it[2].symbol]) && front) {
          ctx.strokeStyle = rgba(starred[it[2].symbol] ? GOLD : CYAN, 0.9 * A); ctx.lineWidth = 1.4;
          ctx.beginPath(); ctx.arc(it[1][0], it[1][1], rad + 4, 0, 6.2832); ctx.stroke();
        }
        if (front && it[0][2] > 0.3) {
          var symU = it[2].symbol, sc = Math.min(zoom, 2.2) * it[0][3];
          // Shockwave: three rings race out from the base the first time a
          // price alert fires or the stock enters its buy zone…
          for (var wi = 0; !replayMode && wi < waves.length; wi++) {
            var wv = waves[wi]; if (wv.symbol !== symU) continue;
            var wcol = wv.kind === 'alert' ? ALERT_GOLD : POS;
            for (var rr2 = 0; rr2 < 3; rr2++) {
              var age = time - wv.t0 - rr2 * 0.45;
              if (age < 0 || age > 2.2) continue;
              var wr = (6 + age * 62) * sc, wa = (1 - age / 2.2);
              ctx.strokeStyle = rgba(wcol, 0.9 * wa * A); ctx.lineWidth = 2.4 * wa + 0.6;
              ctx.shadowColor = rgba(wcol, 0.9 * wa); ctx.shadowBlur = 14 * wa;
              ctx.beginPath(); ctx.ellipse(it[0][0], it[0][1], wr, wr * 0.62, 0, 0, 6.2832); ctx.stroke();
            }
            ctx.shadowBlur = 0;
            if (time - wv.t0 < 1.2) {   // a flash up the tower
              ctx.strokeStyle = rgba(wcol, (1 - (time - wv.t0) / 1.2) * A); ctx.lineWidth = 3;
              ctx.beginPath(); ctx.moveTo(it[0][0], it[0][1]); ctx.lineTo(it[1][0], it[1][1]); ctx.stroke();
            }
          }
          // …then a soft echo every few seconds while it stays true.
          var fk = replayMode ? null : flagged[symU];
          if (fk && !reduceMotion) {
            var ph2 = ((time + (symU.charCodeAt(0) % 7) * 0.4) % 4.5) / 4.5;
            if (ph2 < 0.55) {
              var er = (5 + ph2 / 0.55 * 34) * sc, ea = 1 - ph2 / 0.55;
              ctx.strokeStyle = rgba(fk === 'alert' ? ALERT_GOLD : POS, 0.6 * ea * A); ctx.lineWidth = 1.6;
              ctx.beginPath(); ctx.ellipse(it[0][0], it[0][1], er, er * 0.62, 0, 0, 6.2832); ctx.stroke();
            }
          }
          // Earnings this week: a dashed violet ring that pulses on the cap.
          if (it[2].earn != null) {
            var pulse2 = reduceMotion ? 0 : Math.sin(time * 3.2) * 1.6;
            ctx.save();
            ctx.setLineDash([3, 3]); ctx.lineDashOffset = reduceMotion ? 0 : -time * 8;
            ctx.strokeStyle = rgba(VIOLET, 0.95 * A); ctx.lineWidth = 1.6;
            ctx.shadowColor = rgba(VIOLET, 0.9); ctx.shadowBlur = 10;
            ctx.beginPath(); ctx.arc(it[1][0], it[1][1], rad + 7 + pulse2, 0, 6.2832); ctx.stroke();
            ctx.restore();
          }
          // Setup score: a progress arc in the page accent, clockwise from
          // twelve o'clock, filled score/10. 8+ (B+ and better) glows.
          var scS = it[2].score;
          if (scS && scS.s) {
            var rS = rad + (it[2].earn != null ? 12 : 6.5), strongS = scS.s >= 8;
            ctx.save();
            ctx.lineCap = 'round';
            ctx.strokeStyle = 'rgba(255,255,255,' + (0.12 * A).toFixed(3) + ')'; ctx.lineWidth = 2;
            ctx.beginPath(); ctx.arc(it[1][0], it[1][1], rS, 0, 6.2832); ctx.stroke();
            ctx.strokeStyle = rgba(GOLD, (strongS ? 1 : 0.8) * A); ctx.lineWidth = strongS ? 2.6 : 2;
            if (strongS) { ctx.shadowColor = rgba(GOLD, 0.95); ctx.shadowBlur = 10; }
            ctx.beginPath(); ctx.arc(it[1][0], it[1][1], rS, -Math.PI / 2, -Math.PI / 2 + 6.2832 * Math.min(scS.s, 10) / 10); ctx.stroke();
            ctx.restore();
          }
        }
        if (isSel) {
          var pr = rad * 2.6 + 4 + Math.sin(time * 4) * 2;
          ctx.strokeStyle = rgba(GOLD, 0.95); ctx.lineWidth = 1.5;
          ctx.beginPath(); ctx.arc(it[1][0], it[1][1], pr, 0, 6.2832); ctx.stroke();
        }
        if (sceneOn) {
          // A stock that is an orbit chip keeps its gold ring, not a second name tag.
          var nq = it[2], calm = zoom < 1.2 && !pMode && !(focusKey && nq.region === focusKey);
          // Whole globe: no ticker names — just the sector tabs. Tap a tab (or
          // zoom) to open that sector with every name; hover/selection still shows one.
          var matters = isSel || isHov;
          if (front && it[0][2] > (zoom < 1.2 ? 0.42 : 0.33) && (!calm || matters) && (isSel || isHov || zoom >= 1.2 || !chipSet[nq.symbol])) {
            var pri = (isSel || isHov ? 1e4 : 0) + (starred[it[2].symbol] ? 500 : 0) + (focusKey && it[2].region === focusKey ? 300 : 0)
              + (!replayMode && flagged[it[2].symbol] ? 400 : 0) + (it[2].earn != null ? 250 : 0) + (pMode ? (it[2].weight || 0) * 20 : 0)
              + Math.abs(it[2].chg || 0) * 10 + it[1][2] * 5;
            cands.push({ it: it, pri: pri, sel: isSel || isHov, A: A });
          }
        } else if (front && it[1][2] > 0.15 && (isSel || isHov || (!selected && (!labelSet || labelSet[it[2].symbol])))) {
          ctx.font = '600 ' + (W > 520 ? 12 : 10) + 'px "IBM Plex Mono", ui-monospace, monospace';
          ctx.textBaseline = 'middle';
          var label = it[2].symbol + (it[2].chg != null ? ' ' + (it[2].chg >= 0 ? '+' : '') + Number(it[2].chg).toFixed(2) + '%' : '');
          var lx2 = it[1][0] + 7, ly2 = it[1][1];
          var tw = ctx.measureText(label).width;
          if (lx2 + tw > W - 4) lx2 = it[1][0] - 7 - tw;
          ctx.fillStyle = 'rgba(3,7,15,0.72)';
          ctx.fillRect(lx2 - 3, ly2 - (W > 520 ? 8 : 7), tw + 6, W > 520 ? 16 : 14);
          ctx.fillStyle = rgba(it[3], Math.min(1, 0.55 + it[1][2]));
          ctx.fillText(label, lx2, ly2);
        }
      }
      // Ticker tags on the towers, most important first; when two would
      // collide the less important one waits (zoom in to reveal it).
      if (sceneOn) {
        cands.sort(function (a, b) { return b.pri - a.pri; });
        var fs = Math.round(Math.min(10.5 + (zoom - 1) * 1.6, 13.5) * (W > 520 ? 1 : 0.92));
        ctx.font = '700 ' + fs + 'px "IBM Plex Mono", ui-monospace, monospace';
        ctx.textBaseline = 'middle';
        var hiddenNow = {}, fkey = fs + '|';
        for (var c = 0; c < cands.length; c++) {
          var cd = cands[c], nd2 = cd.it[2], tip2 = cd.it[1];
          var showPct = cd.sel || zoom >= 1.6 || starred[nd2.symbol];
          var txt = nd2.symbol + (pMode && nd2.weight != null ? ' ' + Number(nd2.weight).toFixed(nd2.weight < 10 ? 1 : 0) + '%'
            : (showPct && nd2.chg != null ? ' ' + (nd2.chg >= 0 ? '+' : '') + Number(nd2.chg).toFixed(2) + '%' : ''));
          var eTxt = nd2.earn != null ? (nd2.earn === 0 ? ' TODAY' : ' ' + nd2.earn + 'd') : '';
          txt += eTxt;
          var lg = logoFor(nd2.symbol), lgS = fs + 1, lgW = lg ? lgS + 4 : 0;
          var tw3 = textW(fkey + txt, txt), ph = fs + 7, pw = tw3 + 12 + lgW;
          var spots = [[tip2[0] - pw / 2, tip2[1] - ph - 6], [tip2[0] + 8, tip2[1] - ph / 2], [tip2[0] - pw - 8, tip2[1] - ph / 2], [tip2[0] - pw / 2, tip2[1] + 6]];
          var placed = null;
          for (var sp2 = 0; sp2 < spots.length; sp2++) {
            var bx2 = [spots[sp2][0], spots[sp2][1], spots[sp2][0] + pw, spots[sp2][1] + ph];
            if (bx2[0] < 2 || bx2[2] > W - 2 || bx2[1] < 2 || bx2[3] > H - 2) continue;
            if (cd.sel || boxFree(bx2)) { placed = bx2; break; }
          }
          if (!placed) { if (nd2.region) hiddenNow[nd2.region] = (hiddenNow[nd2.region] || 0) + 1; continue; }
          tagBoxes.push(placed);
          var colL = cd.it[3], aL = Math.max(0.35, cd.A);
          ctx.fillStyle = 'rgba(3,10,22,' + (0.86 * aL).toFixed(2) + ')';
          ctx.strokeStyle = rgba(colL, 0.75 * aL); ctx.lineWidth = 1;
          ctx.beginPath();
          if (ctx.roundRect) ctx.roundRect(placed[0], placed[1], pw, ph, 6); else ctx.rect(placed[0], placed[1], pw, ph);
          ctx.fill(); ctx.stroke();
          if (lg) drawLogo(ctx, lg, placed[0] + 5, placed[1] + (ph - lgS) / 2, lgS, aL);
          var tx0 = placed[0] + 6 + lgW;
          ctx.fillStyle = 'rgba(232,241,255,' + aL.toFixed(2) + ')';
          var symW = textW(fkey + nd2.symbol, nd2.symbol);
          ctx.fillText(nd2.symbol, tx0, placed[1] + ph / 2 + 0.5);
          var mid = txt.slice(nd2.symbol.length, txt.length - eTxt.length);
          if (mid) { ctx.fillStyle = pMode ? 'rgba(255,227,161,' + aL.toFixed(2) + ')' : rgba(colL, aL); ctx.fillText(mid, tx0 + symW, placed[1] + ph / 2 + 0.5); }
          if (eTxt) { ctx.fillStyle = rgba(VIOLET, aL); ctx.fillText(eTxt, tx0 + symW + textW(fkey + mid, mid), placed[1] + ph / 2 + 0.5); }
        }
        lastHidden = hiddenNow;
      }
      // Sector signs go on top of pins and labels.
      for (var sq = 0; sq < signQueue.length; sq++) signQueue[sq]();
    }
    tasks.push(function () { placeCard(); });
    tasks.push(draw);
    draw(0, 0);
  }

  /* ─────────────────────────── 3. Tilt ─────────────────────────── */
  function initTilt() {
    if (!finePointer || reduceMotion) return;
    var SEL = '.liq-page .cc-card, .workspace-paths a, .hx .stat, .risk-stat-card, .schwab-bal-card, .learn-card';
    var active = null, timer = 0;
    function release(el) {
      el.style.removeProperty('--cc-rx'); el.style.removeProperty('--cc-ry');
      clearTimeout(timer);
      timer = setTimeout(function () { if (el !== active) el.classList.remove('cc27-tilt'); }, 320);
    }
    document.addEventListener('pointerover', function (e) {
      var el = e.target.closest && e.target.closest(SEL);
      if (el === active) return;
      if (active) release(active);
      active = el;
      if (el) el.classList.add('cc27-tilt');
    }, { passive: true });
    document.addEventListener('pointermove', function (e) {
      if (!active) return;
      var r = active.getBoundingClientRect();
      if (r.width > 900) return; // full-width panels stay flat
      var px = (e.clientX - r.left) / r.width - 0.5, py = (e.clientY - r.top) / r.height - 0.5;
      var max = r.width > 500 ? 2 : 4;
      active.style.setProperty('--cc-ry', (px * max).toFixed(2) + 'deg');
      active.style.setProperty('--cc-rx', (-py * max).toFixed(2) + 'deg');
    }, { passive: true });
    document.addEventListener('pointerleave', function () { if (active) { release(active); active = null; } });
  }

  function start() {
    initBackdrop();
    document.querySelectorAll('[data-cc3d-orb]').forEach(initOrb);
    initTilt();
    if (!reduceMotion) requestAnimationFrame(loop);
  }
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', start);
  else start();
})();
