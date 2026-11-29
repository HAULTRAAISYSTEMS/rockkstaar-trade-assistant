/* Performance → Outlook & predictions.
   Projection cone, goal odds, stress tests, mix & concentration, holdings
   outlook, the daily value record and income, from /api/wealth/outlook
   (and /api/wealth/outlook/holdings for the per-holding valuation read). */
(function () {
  "use strict";
  const root = document.getElementById("pc-outlook");
  if (!root) return;
  const accountSel = document.getElementById("pc-account");
  const $ = (id) => document.getElementById(id);
  const SECTOR = { XLK: "Technology", SMH: "Semiconductors", XLC: "Communications", XLY: "Consumer", XLP: "Staples",
    XLE: "Energy", XLF: "Financials", XLV: "Healthcare", XLI: "Industrials", XLB: "Materials", XLRE: "Real estate",
    XLU: "Utilities", Other: "Other" };
  let data = null, years = 10, contribTimer = null;

  const money = (v, d = 0) => v == null || !isFinite(v) ? "—" : (v < 0 ? "−" : "") + "$" +
    Math.abs(v).toLocaleString("en-US", { minimumFractionDigits: d, maximumFractionDigits: d });
  const short = (v) => {
    if (v == null || !isFinite(v)) return "—";
    const a = Math.abs(v), s = a >= 1e6 ? (a / 1e6).toFixed(a >= 1e7 ? 1 : 2) + "M" : a >= 1e3 ? (a / 1e3).toFixed(a >= 1e5 ? 0 : 1) + "K" : a.toFixed(0);
    return (v < 0 ? "−$" : "$") + s;
  };
  const pct = (v, d = 1, sign = true) => v == null || !isFinite(v) ? "—" : (sign && v > 0 ? "+" : "") + (v * 100).toFixed(d) + "%";
  const esc = (t) => { const e = document.createElement("span"); e.textContent = t == null ? "" : String(t); return e.innerHTML; };
  const scopeQuery = () => accountSel && accountSel.value !== "all" ? "p=" + encodeURIComponent(accountSel.value) : "";

  function load(extra) {
    const q = [scopeQuery(), extra || ""].filter(Boolean).join("&");
    $("po-readout").textContent = "Loading projection…";
    return fetch(root.dataset.api + (q ? "?" + q : ""), { credentials: "same-origin", cache: "no-store" })
      .then(r => r.ok ? r.json() : null)
      .then(d => {
        if (!d || !d.ok) { $("po-readout").textContent = (d && d.error) || "The outlook is unavailable right now."; return; }
        data = d;
        const c = $("po-contrib"); if (document.activeElement !== c) c.value = Math.round(d.contribution || 0);
        renderCone(); renderGoals(); renderStress(); renderMix(); renderTrack(); renderIncome();
        $("po-assume-text").dataset.mu = d.mu;
      })
      .catch(() => { $("po-readout").textContent = "The outlook is unavailable right now."; });
  }

  // ── Projection cone ──
  function renderCone() {
    const svg = $("po-cone"), b = data.projection.bands, paid = data.projection.contributed;
    const n = years, W = 640, H = 260, P = { l: 6, r: 6, t: 10, b: 22 };
    const hi = Math.max(...b.p90.slice(0, n + 1)) * 1.04, lo = 0;
    const x = i => P.l + i / n * (W - P.l - P.r), y = v => H - P.b - (v - lo) / (hi - lo) * (H - P.t - P.b);
    const line = arr => arr.slice(0, n + 1).map((v, i) => (i ? "L" : "M") + x(i).toFixed(1) + " " + y(v).toFixed(1)).join(" ");
    const area = (top, bot) => line(top) + " " + bot.slice(0, n + 1).map((v, i) => [i, v]).reverse()
      .map(([i, v]) => "L" + x(i).toFixed(1) + " " + y(v).toFixed(1)).join(" ") + " Z";
    let grid = "";
    for (let k = 1; k <= 4; k++) {
      const v = hi * k / 4, yy = y(v).toFixed(1);
      grid += `<line x1="${P.l}" x2="${W - P.r}" y1="${yy}" y2="${yy}" class="po-grid"/><text x="${W - P.r}" y="${yy - 3}" class="po-ax" text-anchor="end">${short(v)}</text>`;
    }
    let ticks = "";
    const step = n <= 10 ? (n <= 5 ? 1 : 2) : 5;
    for (let i = 0; i <= n; i += step) ticks += `<text x="${x(i).toFixed(1)}" y="${H - 6}" class="po-ax" text-anchor="${i === 0 ? "start" : i === n ? "end" : "middle"}">${data.year0 + i}</text>`;
    svg.innerHTML = grid + ticks +
      `<path d="${area(b.p90, b.p10)}" class="po-wide"/><path d="${area(b.p75, b.p25)}" class="po-band"/>` +
      `<path d="${line(paid)}" class="po-paid"/><path d="${line(b.p50)}" class="po-mid"/>` +
      `<circle cx="${x(n)}" cy="${y(b.p50[n])}" r="4" class="po-end"/>`;
    $("po-readout").innerHTML = `In <b>${n} years</b> (${data.year0 + n}): middle path <b class="po-big">${money(b.p50[n])}</b>` +
      ` · likely ${short(b.p25[n])}–${short(b.p75[n])} · wide ${short(b.p10[n])}–${short(b.p90[n])}` +
      `<small>You’d have put in ${money(paid[n])}. Model: ${pct(data.mu)} a year expected, ${pct(data.sigma, 0, false)} swings.</small>`;
  }

  // ── Goal odds ──
  function goalRow(g) {
    const p = g.probability, tone = p >= 0.7 ? "good" : p >= 0.4 ? "mid" : "low";
    const need = g.contribution_for_80 != null && g.contribution_for_80 > g.contribution
      ? `<small>${money(g.contribution_for_80)}/yr would make it 80%</small>` : (p >= 0.8 ? "<small>On track at your pace</small>" : "");
    return `<li class="is-${tone}"><div class="po-goal-top"><span>${short(g.target)} by ${data.year0 + g.years}</span><b>${Math.round(p * 100)}%</b></div>` +
      `<i class="po-meter"><i style="width:${(p * 100).toFixed(1)}%"></i></i>${need}</li>`;
  }
  function renderGoals() { $("po-goals").innerHTML = (data.goals || []).map(goalRow).join("") || '<li class="po-muted">No goals yet.</li>'; }
  $("po-goal-form").addEventListener("submit", (e) => {
    e.preventDefault();
    const t = parseFloat($("po-target").value), by = parseInt($("po-by").value, 10);
    if (!(t > 0) || !(by > (data ? data.year0 : 2026))) return;
    load(`target=${t}&by=${by}&contribution=${encodeURIComponent($("po-contrib").value || 0)}`);
  });

  // ── Stress test ──
  function renderStress() {
    const rows = data.stress || [];
    $("po-stress").innerHTML = rows.map(s => {
      const w = Math.min(100, Math.abs(s.loss_pct) * 100);
      const per = s.holdings.map(h => `<span>${esc(h.ticker)} <b>${pct(h.drop, 0)}</b>${h.est ? "<em>est.</em>" : ""}</span>`).join("");
      return `<details class="po-sc"><summary><span class="po-sc-name">${esc(s.name)}</span>` +
        `<span class="po-sc-loss">${money(s.loss)} <small>${pct(s.loss_pct, 0)}</small></span>` +
        `<i class="po-sc-bar"><i style="width:${w.toFixed(1)}%"></i><b style="left:${Math.min(100, Math.abs(s.market) * 100).toFixed(1)}%" title="S&P 500 ${pct(s.market, 0)}"></b></i>` +
        `<small class="po-muted">S&amp;P 500 ${pct(s.market, 0)} · it took the market about ${s.recovery_months} months to recover</small></summary>` +
        `<div class="po-sc-per">${per}</div></details>`;
    }).join("") || '<p class="po-muted">No holdings to test.</p>';
  }

  // ── Mix & concentration ──
  function bars(el, items, fmt, signed) {
    const max = Math.max(...items.map(i => Math.abs(i.v)), 1e-9);
    el.innerHTML = items.map(i => `<div class="po-bar${signed ? (i.v >= 0 ? " is-up" : " is-dn") : ""}"><span>${esc(i.k)}</span>` +
      `<i><i style="width:${(Math.abs(i.v) / max * 100).toFixed(1)}%"></i></i><b>${fmt(i.v)}</b></div>`).join("");
  }
  function renderMix() {
    const hs = data.holdings || [], total = hs.reduce((a, h) => a + (h.value || 0), 0);
    const eff = total ? 1 / hs.reduce((a, h) => a + Math.pow((h.value || 0) / total, 2), 0) : 0;
    const top2 = hs.map(h => h.value || 0).sort((a, b) => b - a).slice(0, 2).reduce((a, b) => a + b, 0) / (total || 1);
    const score = Math.max(0, Math.min(100, eff / 15 * 100));
    const word = eff >= 10 ? "Diversified" : eff >= 5 ? "Moderate" : "Concentrated";
    $("po-gauge").innerHTML = `<div class="po-g"><svg viewBox="0 0 120 70"><path d="M10 64 A50 50 0 0 1 110 64" class="po-g-bg"/>` +
      `<path d="M10 64 A50 50 0 0 1 110 64" class="po-g-fg" pathLength="100" style="stroke-dasharray:${score.toFixed(1)} 100"/></svg>` +
      `<div><b>${word}</b><small>Behaves like ${eff.toFixed(1)} equal holdings · top two are ${Math.round(top2 * 100)}%</small></div></div>`;
    const sec = {};
    hs.forEach(h => { const k = SECTOR[h.sector] || h.sector || "Other"; sec[k] = (sec[k] || 0) + (h.value || 0); });
    if (data.cash > 0) sec.Cash = (sec.Cash || 0) + data.cash;
    const all = total + Math.max(0, data.cash || 0);
    bars($("po-sectors"), Object.entries(sec).sort((a, b) => b[1] - a[1]).map(([k, v]) => ({ k, v: v / all })), v => Math.round(v * 100) + "%");
    bars($("po-pl"), hs.filter(h => h.cost).map(h => ({ k: h.ticker, v: h.value - h.cost }))
      .sort((a, b) => b.v - a.v), v => (v >= 0 ? "+" : "") + money(v), true);
  }

  // ── Value record ──
  function renderTrack() {
    const log = data.value_log || [], svg = $("po-track");
    // Recording runs quietly; the card appears once there is a line to draw.
    $("po-track-rec").hidden = log.length < 2;
    showTrackCard();
    if (log.length < 2) { svg.innerHTML = ""; return; }
    $("po-track-note").textContent = "Since " + log[0].day + " · saved each day you open this page.";
    const W = 640, H = 140, vs = log.map(r => r.value), lo = Math.min(...vs) * 0.995, hi = Math.max(...vs) * 1.005;
    const x = i => 4 + i / (log.length - 1) * (W - 8), y = v => H - 18 - (v - lo) / (hi - lo || 1) * (H - 28);
    const d = vs.map((v, i) => (i ? "L" : "M") + x(i).toFixed(1) + " " + y(v).toFixed(1)).join(" ");
    const up = vs[vs.length - 1] >= vs[0];
    svg.innerHTML = `<path d="${d} L${x(vs.length - 1)} ${H - 18} L4 ${H - 18} Z" class="po-tr-a ${up ? "up" : "dn"}"/><path d="${d}" class="po-tr-l ${up ? "up" : "dn"}"/>` +
      `<text x="4" y="${H - 4}" class="po-ax">${log[0].day}</text><text x="${W - 4}" y="${H - 4}" class="po-ax" text-anchor="end">${log[log.length - 1].day}</text>`;
    const chg = vs[vs.length - 1] - vs[0];
    $("po-track-note").innerHTML = `Recorded since ${log[0].day}: <b class="${up ? "po-up" : "po-dn"}">${chg >= 0 ? "+" : ""}${money(chg)}</b> (${log.length} days).`;
  }

  // ── Income ──
  function showTrackCard() {
    $("po-track-card").hidden = $("po-track-rec").hidden && $("po-track-inc").hidden;
  }
  function renderIncome() {
    const inc = data.income || {};
    $("po-track-inc").hidden = !(inc.annual > 0);
    showTrackCard();
    $("po-income").innerHTML = inc.annual > 0
      ? `<div><small>Last 12 months</small><b>${money(inc.annual, 2)}</b><small>${pct(inc.yield, 2, false)} yield</small></div>` +
        `<div><small>In 10 years, reinvested</small><b>${money(inc.in_10y, 2)}</b><small>at ${pct(inc.growth, 0, false)} yearly raises</small></div>`
      : `<p class="po-muted">No dividends recorded in the last 12 months — this is a growth mix, so its return comes from price.</p>`;
  }

  // ── Holdings outlook (valuation read per holding) ──
  function loadHoldings() {
    const q = scopeQuery();
    fetch(root.dataset.holdingsApi + (q ? "?" + q : ""), { credentials: "same-origin", cache: "no-store" })
      .then(r => r.ok ? r.json() : null).then(d => {
        const body = $("po-holdings");
        if (!d || !d.ok || !d.holdings.length) { body.innerHTML = '<tr><td colspan="9" class="po-muted">No holdings.</td></tr>'; return; }
        const model = {}; (data && data.holdings || []).forEach(h => model[h.ticker] = h);
        body.innerHTML = d.holdings.map(h => {
          const m = model[h.ticker] || {};
          const zone = h.zone ? `<span class="po-zone is-${esc(h.zone_tone || "")}">${esc(h.zone)}</span>` : "—";
          const need = h.implied_fmt ? `<b class="po-word is-${esc(h.tone || "")}">${esc(h.implied_fmt)}</b><small>${esc(h.word || "")}</small>` : "—";
          const val = h.value != null ? h.value : m.value;
          const pl = (val != null && m.cost != null) ? val - m.cost : null;
          const plCell = pl == null ? "—" : `<b class="${pl >= 0 ? "po-up" : "po-dn"}">${pl >= 0 ? "+" : "−"}${money(Math.abs(pl))}</b>` +
            (h.return_pct != null ? `<small>${pct(h.return_pct / 100)}</small>` : "");
          const stockTpl = (document.getElementById("performance-center") || {dataset: {}}).dataset.stock;
          const href = stockTpl ? stockTpl.replace("__TICKER__", encodeURIComponent(h.ticker)) : null;
          const name = href ? `<a href="${esc(href)}">${esc(h.ticker)}</a>` : esc(h.ticker);
          return `<tr><th scope="row">${name}</th><td>${val != null ? money(val) : "—"}</td><td class="po-plc">${plCell}</td>` +
            `<td>${h.weight != null ? Math.round(h.weight * 100) + "%" : "—"}</td>` +
            `<td>${pct(m.mu)}</td><td>${pct(m.vol, 0, false)}</td><td>${zone}</td><td>${need}</td><td>${esc(h.delivered_fmt || "—")}</td></tr>`;
        }).join("");
      }).catch(() => {});
  }

  root.querySelectorAll("[data-po-years]").forEach(btn => btn.addEventListener("click", () => {
    years = parseInt(btn.dataset.poYears, 10);
    root.querySelectorAll("[data-po-years]").forEach(b => b.classList.toggle("is-on", b === btn));
    if (data) renderCone();
  }));
  $("po-contrib").addEventListener("input", () => {
    clearTimeout(contribTimer);
    contribTimer = setTimeout(() => load("contribution=" + encodeURIComponent($("po-contrib").value || 0)), 500);
  });
  if (accountSel) accountSel.addEventListener("change", () => { load(); loadHoldings(); });
  load().then(loadHoldings);
})();
