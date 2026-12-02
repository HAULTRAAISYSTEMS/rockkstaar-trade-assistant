/* Valuation Intelligence page: loads /api/wealth/valuation/<T>, draws the
   zone spectrum, scenarios, reverse DCF, methods and multiples, and re-prices
   when the assumptions lab changes. */
(function () {
  "use strict";
  var root = document.getElementById("valuation");
  if (!root) return;
  var ticker = root.dataset.ticker;
  var form = root.querySelector('[data-f="search"]');
  if (form) form.addEventListener("submit", function (e) {
    e.preventDefault();
    var t = (form.ticker.value || "").trim().toUpperCase();
    if (t) location.href = root.dataset.page + "?ticker=" + encodeURIComponent(t);
  });
  if (!ticker) return;

  var $ = function (s) { return root.querySelector(s); };
  var f = function (k) { return root.querySelector('[data-f="' + k + '"]'); };
  var esc = function (s) { return String(s == null ? "" : s).replace(/[&<>"']/g, function (c) { return {"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"}[c]; }); };
  var money = function (v) { return v == null ? "—" : "$" + Number(v).toLocaleString(undefined, {minimumFractionDigits: 2, maximumFractionDigits: 2}); };
  var pct = function (v, d, sign) { if (v == null) return "—"; var s = (v * 100).toFixed(d == null ? 0 : d); return (sign && v > 0 ? "+" : "") + s + "%"; };
  var ZL = {deep: "Deep value", attractive: "Attractive", fair: "Fair value", expensive: "Expensive", extreme: "Extremely expensive"};
  var state = function (s) { root.querySelectorAll("[data-state]").forEach(function (el) { el.hidden = el.dataset.state !== s; }); };
  var lab = f("lab"), defaults = null, timer = null, seq = 0;

  function load(params) {
    var my = ++seq;
    var url = root.dataset.api.replace("__T__", encodeURIComponent(ticker));
    if (params) url += "?" + new URLSearchParams(params).toString();
    if (!defaults) state("loading"); else root.classList.add("is-busy");
    fetch(url, {credentials: "same-origin", headers: {Accept: "application/json"}})
      .then(function (r) { return r.json().then(function (j) { return {ok: r.ok, j: j}; }); })
      .then(function (res) {
        if (my !== seq) return;
        root.classList.remove("is-busy");
        var d = res.j || {};
        if (!res.ok || !d.ok) throw new Error(d.error || "Request failed");
        if (!d.available) throw new Error(d.note || "Not enough data to value " + ticker + ".");
        render(d); state("ready");
      })
      .catch(function (e) { if (my !== seq) return; root.classList.remove("is-busy"); f("error").textContent = e.message; state("error"); });
  }

  function render(d) {
    var z = d.zone;
    root.dataset.zone = z || "";
    f("company").textContent = [d.company, d.industry || d.sector].filter(Boolean).join(" · ") || "";
    f("zone").textContent = d.zone_label || "No price";
    f("zone").className = "z-" + (z || "none");
    f("headline").textContent = d.headline || "";
    f("confidence").textContent = (d.confidence || "low").toUpperCase() + " confidence";
    f("confidence").className = "conf-" + d.confidence;
    f("price-src").textContent = d.price_source ? "Price · " + d.price_source : "Price";
    f("edited").hidden = !(d.edited && d.edited.length);
    f("price").textContent = money(d.price);
    f("fair").textContent = d.fair_fmt;
    f("start").textContent = d.ladder.start_fmt;
    f("mos").textContent = pct(d.margin_of_safety) + " margin of safety";
    f("ret").textContent = d.return_range ? pct(d.return_range.low, 0, true) + " → " + pct(d.return_range.high, 0, true) : "—";
    spectrum(d);
    var ch = f("change");
    ch.hidden = !d.change;
    if (d.change) { ch.innerHTML = "<i>" + (d.change.changed ? "Zone change" : "Steady") + "</i>" + esc(d.change.line); ch.className = "vx-change" + (d.change.changed ? " is-moved" : ""); }
    scenarios(d); reverse(d); methods(d); multiples(d);
    f("quality-line").textContent = d.quality_scored
      ? "Your Moat and CEO scores average " + d.quality.toFixed(1) + "/10. That sets a " + pct(d.margin_of_safety) + " margin of safety — it does not raise or lower the fair value."
      : "Score Moat and CEO in M.C.F.F. to tune the margin of safety. Until then it uses the middle setting (" + pct(d.margin_of_safety) + ").";
    f("principles").innerHTML = (d.principles || []).map(function (p) { return "<li>" + esc(p) + "</li>"; }).join("");
    f("peers").textContent = d.peers.note;
    f("research-link").href = root.dataset.research + "?ticker=" + encodeURIComponent(d.ticker);
    f("asof").textContent = d.price_as_of ? "Price as of " + d.price_as_of + "." : "";
    if (!defaults) { defaults = d.defaults; setLab(d.assumptions); }
    f("lab-note").textContent = d.edited && d.edited.length ? "Edited: " + d.edited.join(", ") : "Default assumptions";
  }

  function spectrum(d) {
    var b = d.bands, lo = b[0].hi * 0.75, hi = b[4].lo * 1.25, p = d.price;
    if (p) { lo = Math.min(lo, p * 0.92); hi = Math.max(hi, p * 1.08); }
    var pos = function (v) { return Math.max(0, Math.min(100, (v - lo) / (hi - lo) * 100)); };
    var html = '<div class="sp-track">';
    b.forEach(function (x) {
      var a = x.lo == null ? 0 : pos(x.lo), e = x.hi == null ? 100 : pos(x.hi);
      html += '<div class="sp-band z-' + x.key + (x.current ? " is-on" : "") + '" style="left:' + a + "%;width:" + (e - a) + '%"><span>' + esc(x.label) + "</span></div>";
    });
    html += '<div class="sp-fair" style="left:' + pos(d.fair) + '%"><em>Fair ' + esc(d.fair_fmt) + "</em></div>";
    if (p) html += '<div class="sp-pin" style="left:' + pos(p) + '%"><b>' + money(p) + "</b></div>";
    html += "</div><div class=\"sp-ticks\">";
    b.forEach(function (x) { if (x.hi) html += '<span style="left:' + pos(x.hi) + '%">' + esc(x.hi_fmt) + "</span>"; });
    f("spectrum").innerHTML = html + "</div>";
  }

  function scenarios(d) {
    f("scenarios").innerHTML = d.scenarios.map(function (s) {
      var up = s.vs_price != null && s.vs_price >= 0;
      return '<article class="sc sc-' + s.key + '"><header><b>' + esc(s.label) + "</b><span>" + esc(s.value_fmt) + "</span></header>" +
        '<div class="sc-ret ' + (s.annual_return != null && s.annual_return >= 0 ? "up" : "dn") + '">' + pct(s.annual_return, 1, true) + "<small>a year · 5 yrs</small></div>" +
        '<p class="sc-vs ' + (up ? "up" : "dn") + '">' + (s.vs_price == null ? "" : pct(s.vs_price, 0, true) + " vs price") + "</p>" +
        '<p class="sc-how">' + esc(s.how) + "</p></article>";
    }).join("");
  }

  function reverse(d) {
    var r = d.reverse || {};
    if (r.implied == null) { f("reverse").innerHTML = '<p class="vx-note">' + esc(d.profile.kind === "financial" ? "Not used for banks and insurers — free cash flow does not describe them." : "Needs positive free cash flow.") + "</p>"; return; }
    var max = 0.40, mn = -0.10, w = function (v) { return Math.max(0, Math.min(100, (v - mn) / (max - mn) * 100)); };
    var html = '<div class="rv-scale"><div class="rv-bar rv-need" style="width:' + w(r.implied) + '%"><span>Price needs ' + pct(r.implied) + "/yr</span></div>";
    if (r.delivered != null) html += '<div class="rv-bar rv-did" style="width:' + w(r.delivered) + '%"><span>Delivered ' + pct(r.delivered) + "/yr</span></div>";
    html += "</div><p>" + esc(r.line) + "</p>";
    f("reverse").innerHTML = html;
  }

  function methods(d) {
    var vals = d.methods.map(function (m) { return m.value; }).concat([d.price || 0]);
    var mx = Math.max.apply(null, vals) * 1.08;
    f("methods").innerHTML = d.methods.map(function (m) {
      return '<div class="mt"><div class="mt-top"><b>' + esc(m.label) + "</b><span>" + esc(m.value_fmt) +
        (m.vs_price != null ? ' <em class="' + (m.vs_price >= 0 ? "up" : "dn") + '">' + pct(m.vs_price, 0, true) + "</em>" : "") + "</span></div>" +
        '<div class="mt-bar"><i style="width:' + (m.value / mx * 100) + '%"></i>' + (d.price ? '<u style="left:' + (d.price / mx * 100) + '%" title="Price"></u>' : "") + "</div>" +
        '<p>' + esc(m.how) + "</p></div>";
    }).join("");
    var notes = [d.profile.note, d.basis_note].filter(Boolean);
    f("profile").hidden = !notes.length;
    f("profile").textContent = notes.join(" ");
  }

  function multiples(d) {
    f("multiples").innerHTML = d.multiples.map(function (m) {
      var rg = m.range ? '<div class="ml-rng" title="' + esc(m.range_fmt) + '"><i></i>' + (m.position != null ? '<b style="left:' + (m.position * 100) + '%"></b>' : "") + "</div><small>" + esc(m.range_fmt) + "</small>" : "<small>" + esc(m.note) + "</small>";
      return '<div class="ml tone-' + m.tone + '"><span class="ml-l">' + esc(m.label) + '</span><b class="ml-v">' + esc(m.fmt) + '</b><div class="ml-r">' + rg + "</div></div>";
    }).join("");
  }

  // ── assumptions lab ──
  var fmt = {growth: function (v) { return v + "%"; }, discount: function (v) { return v + "%"; }, terminal: function (v) { return v + "%"; }, years: function (v) { return v + " yrs"; }};
  function setLab(a) {
    ["growth", "discount", "terminal"].forEach(function (k) { if (a[k] != null) lab[k].value = +(a[k] * 100).toFixed(2); });
    lab.years.value = a.years;
    outs();
  }
  function outs() { lab.querySelectorAll("[data-out]").forEach(function (o) { o.textContent = fmt[o.dataset.out](lab[o.dataset.out].value); }); }
  lab.addEventListener("input", function () {
    outs();
    clearTimeout(timer);
    timer = setTimeout(function () {
      load({growth: lab.growth.value, discount: lab.discount.value, terminal: lab.terminal.value, years: lab.years.value});
    }, 260);
  });
  root.addEventListener("click", function (e) {
    var a = e.target.closest("[data-action]");
    if (!a) return;
    if (a.dataset.action === "reset" && defaults) { setLab(defaults); load(); }
    if (a.dataset.action === "retry") load();
  });
  var legacyPanel = root.querySelector('[data-legacy-valuation]');
  if (!legacyPanel || legacyPanel.open) load();
  else legacyPanel.addEventListener('toggle', function onOpen() {
    if (!legacyPanel.open) return;
    legacyPanel.removeEventListener('toggle', onOpen);
    load();
  });
})();
