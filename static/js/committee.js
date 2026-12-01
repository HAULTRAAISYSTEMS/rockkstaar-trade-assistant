/* Investment Committee page: dossier, budget, convene (background job + poll),
   seats around the table, clashes, views, past meetings. */
(function () {
  "use strict";
  var root = document.getElementById("committee");
  if (!root) return;
  var ticker = root.dataset.ticker;
  var form = root.querySelector('[data-f="search"]');
  if (form) form.addEventListener("submit", function (e) {
    e.preventDefault();
    var t = (form.ticker.value || "").trim().toUpperCase();
    if (t) location.href = root.dataset.page + "?ticker=" + encodeURIComponent(t);
  });
  if (!ticker) return;

  var f = function (k) { return root.querySelector('[data-f="' + k + '"]'); };
  var esc = function (s) { return String(s == null ? "" : s).replace(/[&<>"']/g, function (c) { return {"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"}[c]; }); };
  var api = root.dataset.api.replace("__T__", encodeURIComponent(ticker));
  var csrf = (document.querySelector('meta[name="csrf-token"]') || {}).content || "";
  var state = function (s) { root.querySelectorAll("[data-state]").forEach(function (el) { el.hidden = el.dataset.state !== s; }); };
  var D = null, shown = null;
  var ROLES = ["quality", "financials", "growth", "valuation", "risk", "bear", "planner"];
  var SHORT = {quality: "Quality", financials: "Financials", growth: "Growth", valuation: "Valuation", risk: "Risk", bear: "Skeptic", planner: "Planner"};
  var SIDE = function (s) { return s === "buy" || s === "accumulate" ? "for" : s === "avoid" ? "against" : "wait"; };

  function getJSON(url, opts) {
    return fetch(url, Object.assign({credentials: "same-origin", headers: {Accept: "application/json", "Content-Type": "application/json", "X-CSRFToken": csrf}}, opts || {}))
      .then(function (r) { return r.json().catch(function () { return {ok: false, error: "Bad response (" + r.status + ")"}; }); });
  }

  function load() {
    state("loading");
    getJSON(api).then(function (d) {
      if (!d.ok) throw new Error(d.error || "Request failed");
      D = d; render(); state("ready");
      if (d.sessions && d.sessions.length) show(d.sessions[d.sessions.length - 1]);
      else seats(null);
    }).catch(function (e) { f("error").textContent = e.message; state("error"); });
  }

  function render() {
    var b = D.budget || {}, dep = f("depth");
    dep.innerHTML = Object.keys(b.depths || {}).map(function (k) {
      return '<option value="' + k + '">' + esc(b.depths[k]) + " · ~$" + (b.estimate[k] || 0).toFixed(2) + "</option>";
    }).join("");
    f("budget").innerHTML = "AI today <b>$" + (b.spent || 0).toFixed(2) + "</b> of $" + (b.cap || 0).toFixed(2) + " daily limit (shared with M.C.F.F. research)";
    var facts = D.dossier.facts || [];
    f("dossier-count").textContent = facts.length + " facts";
    f("missing").textContent = D.dossier.missing.length ? "Not available to the committee: " + D.dossier.missing.join(", ") + "." : "Every section is available.";
    var bySec = {};
    facts.forEach(function (x) { (bySec[x.section] = bySec[x.section] || []).push(x); });
    var names = {mcff: "M.C.F.F.", valuation: "Valuation", portfolio: "Your portfolio", plan: "Your plan"};
    f("dossier").innerHTML = Object.keys(bySec).map(function (s) {
      return '<div class="ic-sec"><h3>' + esc(names[s] || s) + "</h3>" + bySec[s].map(function (x) {
        return '<p data-fact="' + x.id + '"><i>' + x.id + "</i><b>" + esc(x.label) + "</b> " + esc(x.value) + ' <small>' + esc(x.source) + "</small></p>";
      }).join("") + "</div>";
    }).join("");
    f("link-mcff").href = root.dataset.mcff + "?tab=mcff&ticker=" + encodeURIComponent(ticker);
    f("link-val").href = root.dataset.valuation + "?ticker=" + encodeURIComponent(ticker);
    past();
  }

  function past() {
    var s = D.sessions || [];
    f("past").innerHTML = s.length ? "<h3>Past meetings</h3>" + s.slice().reverse().map(function (m, i) {
      var idx = s.length - 1 - i;
      return '<button type="button" data-session="' + idx + '"' + (shown === m ? ' aria-current="true"' : "") + "><span>" + esc((m.at || "").replace("T", " ").slice(0, 16)) + "</span><b>" + esc(m.outcome.shape) + "</b><small>" + esc(m.depth) + " · $" + (m.cost || 0).toFixed(3) + "</small></button>";
    }).join("") : "";
  }

  function seats(m) {
    var views = {};
    (m ? m.views : []).forEach(function (v) { views[v.role] = v; });
    var o = m ? m.outcome : null, n = ROLES.length;
    var html = '<div class="ic-seats"><svg viewBox="0 0 400 230" class="ic-arc" aria-hidden="true"><path d="M30 210 A170 170 0 0 1 370 210" /></svg>';
    ROLES.forEach(function (r, i) {
      var a = Math.PI - (i / (n - 1)) * Math.PI, x = 50 + (window.innerWidth < 620 ? 37 : 42) * Math.cos(a), y = 88 - 72 * Math.sin(a);
      var v = views[r], cls = v ? "side-" + SIDE(v.stance) : "side-empty";
      html += '<button type="button" class="ic-seat ' + cls + (v && v.overruled ? " is-overruled" : "") + '" style="left:' + x + "%;top:" + y + '%" data-role="' + r + '" title="' + esc(v ? v.label + ": " + v.stance_label : SHORT[r]) + '">' +
        '<span class="ic-ring" style="--c:' + (v ? v.conviction / 5 : 0) + '"></span><b>' + esc(SHORT[r]) + "</b><small>" + esc(v ? v.stance_label : "—") + "</small></button>";
    });
    html += "</div>";
    html += '<div class="ic-centre">' + (o ? "<small>Committee</small><b>" + esc(o.shape) + "</b><p>" + esc(o.line) + '</p><div class="ic-split">' +
      ["for", "wait", "against"].map(function (k) { var c = (o.sides || {})[k] || 0; return c ? '<i class="s-' + k + '" style="flex:' + c + '">' + c + " " + k + "</i>" : ""; }).join("") + "</div>"
      : "<small>Committee</small><b>Not convened</b><p>Seven empty seats. Read the dossier, then convene.</p>") + "</div>";
    f("table").innerHTML = html;
  }

  function show(m) {
    shown = m; seats(m); past();
    known = {}; (m.facts || (D.dossier || {}).facts || []).forEach(function (x) { known[x.id] = true; });
    var o = m.outcome;
    var g = f("gate"); g.hidden = false; g.className = "ic-gate" + (o.blocked ? " is-blocked" : "");
    g.innerHTML = "<i>Rule</i>" + esc(o.gate);
    f("meeting").hidden = false;
    f("clashes-wrap").hidden = !o.clashes.length;
    var byRole = {}; m.views.forEach(function (v) { byRole[v.role] = v; });
    f("clashes").innerHTML = o.clashes.map(function (c) {
      var a = byRole[c.for], b = byRole[c.against];
      return '<div class="ic-clash"><div class="for"><small>' + esc(a.label) + " · " + esc(a.stance_label) + "</small><p>" + esc(a.headline) + '</p></div><span>vs</span><div class="against"><small>' + esc(b.label) + " · " + esc(b.stance_label) + "</small><p>" + esc(b.headline) + "</p></div></div>";
    }).join("");
    f("views").innerHTML = m.views.map(function (v) {
      return '<article class="ic-view side-' + SIDE(v.stance) + '" id="role-' + v.role + '"><header><b>' + esc(v.label) + '</b><span class="ic-stance">' + esc(v.stance_label) + "</span></header>" +
        '<div class="ic-conv" aria-label="Conviction ' + v.conviction + ' of 5">' + [1, 2, 3, 4, 5].map(function (k) { return "<i" + (k <= v.conviction ? ' class="on"' : "") + "></i>"; }).join("") + "</div>" +
        (v.stance_note ? '<p class="ic-over">' + esc(v.stance_note) + "</p>" : "") +
        "<h3>" + esc(v.headline) + "</h3><ul>" + v.points.map(function (p) { return "<li>" + cite(esc(p)) + "</li>"; }).join("") + "</ul>" +
        '<p class="ic-flip"><small>Would change my mind</small>' + cite(esc(v.would_change_mind)) + "</p>" +
        (v.uncited ? '<p class="ic-warnline">No valid citations — treat as opinion only.</p>' : "") + "</article>";
    }).join("");
    f("questions").innerHTML = (m.open_questions || []).map(function (q) { return "<li>" + esc(q) + "</li>"; }).join("") || "<li>None raised.</li>";
    f("minds").innerHTML = m.views.map(function (v) { return "<li><b>" + esc(v.label) + ":</b> " + cite(esc(v.would_change_mind)) + "</li>"; }).join("");
    f("meta").textContent = "Met " + (m.at || "").replace("T", " ").slice(0, 16) + " · " + m.model + " · $" + (m.cost || 0).toFixed(3) +
      (m.dropped_cites ? " · " + m.dropped_cites + " citation(s) to facts that don't exist were removed" : "") +
      (o.missing_roles.length ? " · no readable view from " + o.missing_roles.join(", ") : "");
  }

  // [F3] → a chip that highlights the fact in the dossier
  // A citation to a fact that isn't in the meeting's dossier is shown as unverified.
  var known = {};
  function cite(html) {
    return html.replace(/\[(F\d+)\]/g, function (_, id) {
      return known[id] ? '<a class="ic-cite" href="#" data-cite="' + id + '">' + id + "</a>"
        : '<span class="ic-cite is-bad" title="Not in the dossier — unverified">' + id + "?</span>";
    });
  }

  function convene() {
    var btn = root.querySelector('[data-action="convene"]'), pr = f("progress");
    btn.disabled = true; pr.hidden = false; pr.textContent = "Seating the committee…";
    var t0 = Date.now(), misses = 0;
    getJSON(api, {method: "POST", body: JSON.stringify({depth: f("depth").value})}).then(function poll(d) {
      if (d.pending) {
        var s = Math.round((Date.now() - t0) / 1000);
        pr.textContent = (s < 20 ? "Analysts are reading the dossier… " : s < 45 ? "Arguing it out… " : "Writing up the minutes… ") + s + "s";
        if (Date.now() - t0 > 240000) throw new Error("Still running after 4 minutes — reload in a minute.");
        return new Promise(function (r) { setTimeout(r, 3000); }).then(function () {
          return getJSON(api + "/job/" + d.job).catch(function () { if (++misses > 5) throw new Error("Lost contact with the server."); return {pending: true, job: d.job}; });
        }).then(poll);
      }
      if (!d.ok) throw new Error(d.error || "The meeting failed.");
      D.sessions = (D.sessions || []).concat([d]).slice(-6);
      pr.hidden = true; show(d);
      return getJSON(api).then(function (x) { if (x.ok) { D.budget = x.budget; render(); past(); } });
    }).catch(function (e) { pr.hidden = false; pr.textContent = e.message; })
      .then(function () { btn.disabled = false; });
  }

  root.addEventListener("click", function (e) {
    var a = e.target.closest("[data-action]");
    if (a && a.dataset.action === "convene") convene();
    if (a && a.dataset.action === "retry") load();
    var s = e.target.closest("[data-session]");
    if (s) show(D.sessions[+s.dataset.session]);
    var seat = e.target.closest(".ic-seat");
    if (seat) { var el = document.getElementById("role-" + seat.dataset.role); if (el) { el.scrollIntoView({behavior: "smooth", block: "center"}); el.classList.add("is-flash"); setTimeout(function () { el.classList.remove("is-flash"); }, 1200); } }
    var c = e.target.closest("[data-cite]");
    if (c) {
      e.preventDefault();
      var w = f("dossier-wrap"); w.open = true;
      var p = root.querySelector('[data-fact="' + c.dataset.cite + '"]');
      if (p) { p.scrollIntoView({behavior: "smooth", block: "center"}); p.classList.add("is-flash"); setTimeout(function () { p.classList.remove("is-flash"); }, 1500); }
    }
  });
  load();
})();
