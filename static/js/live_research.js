(function () {
  "use strict";
  var config = window.LR_PUBLIC_CONFIG || {};
  var shell = document.querySelector(".lr-public-shell");
  var feed = document.getElementById("research-feed");
  var featuredFeed = document.getElementById("featured-feed");
  var feedMessage = document.getElementById("feed-message");
  var liveState = document.getElementById("live-state");
  var pollTimer = null, statusTimer = null, cursor = "", failures = 0;
  var priorityRank = {Critical: 0, High: 1, Medium: 2, Low: 3};
  config.alertPrefs = config.alertPrefs || {};

  function csrf() { var meta = document.querySelector('meta[name="csrf-token"]'); return meta ? meta.content : ""; }
  function api(url, method, data) {
    return fetch(url, {method: method, headers: {"Content-Type": "application/json", "X-CSRFToken": csrf()}, body: data === undefined ? undefined : JSON.stringify(data)}).then(function (response) {
      return response.json().then(function (payload) { if (!response.ok) throw new Error(payload.error || "Request failed"); return payload; });
    });
  }
  function node(tag, className, text) { var value = document.createElement(tag); if (className) value.className = className; if (text !== undefined && text !== null) value.textContent = text; return value; }
  function add(parent, child) { parent.appendChild(child); return child; }
  function exactTime(post) { return post.published_at || post.updated_at || ""; }
  function sourceTime(post) { return post.source_published_at || exactTime(post); }
  function relativeTime(value) {
    var date = new Date(value), now = new Date();
    if (isNaN(date.getTime())) return "Time unavailable";
    var seconds = Math.max(0, Math.floor((now.getTime() - date.getTime()) / 1000));
    if (seconds < 60) return "Now";
    if (seconds < 3600) return Math.floor(seconds / 60) + "m ago";
    if (seconds < 86400) return Math.floor(seconds / 3600) + "h ago";
    if (seconds < 172800) return "Yesterday";
    return date.toLocaleDateString(undefined, {month: "short", day: "numeric"});
  }
  function timeNode(value) { var time = node("time", "lr-relative-time", relativeTime(value)); time.dateTime = value || ""; time.dataset.exactTime = value || ""; time.title = value || "Timestamp unavailable"; return time; }
  function refreshTimes() { document.querySelectorAll(".lr-relative-time").forEach(function (time) { time.textContent = relativeTime(time.dataset.exactTime || time.dateTime); }); }
  function formatValue(value) { return value === null || value === undefined ? "" : String(value); }

  function metricsNode(metrics) {
    if (!metrics || !metrics.length) return null;
    var strip = node("div", "lr-public-metrics");
    metrics.forEach(function (metric) {
      var comparison = String(metric.comparison || "not_applicable").toLowerCase();
      var item = add(strip, node("div", "lr-public-metric metric-" + comparison.replace(/[^a-z_]/g, "")));
      add(item, node("b", "", metric.label || "Metric"));
      var values = add(item, node("span"));
      if (metric.actual_value !== null && metric.actual_value !== undefined) values.appendChild(document.createTextNode(formatValue(metric.actual_value) + (metric.unit || "")));
      if (metric.expected_value !== null && metric.expected_value !== undefined) { add(values, node("i", "", " vs ")); values.appendChild(document.createTextNode(formatValue(metric.expected_value) + (metric.unit || ""))); }
      if ((metric.expected_value === null || metric.expected_value === undefined) && metric.previous_value !== null && metric.previous_value !== undefined) { add(values, node("i", "", " prev ")); values.appendChild(document.createTextNode(formatValue(metric.previous_value) + (metric.unit || ""))); }
      add(item, node("em", "", comparison.replace(/_/g, " ")));
    });
    return strip;
  }

  function actionButton(kind, post) {
    if (kind === "save") { var save = node("button", "lr-save" + (post.saved ? " is-saved" : ""), post.saved ? "★ Saved" : "☆ Save"); save.type = "button"; save.dataset.saved = post.saved ? "1" : "0"; return save; }
    var on = !!(config.alertPrefs || {})[post.ticker], alert = node("button", "lr-alert" + (on ? " is-on" : ""), on ? "🔔 Alert on" : "🔕 Alert"); alert.type = "button"; alert.dataset.ticker = post.ticker; alert.dataset.enabled = on ? "1" : "0"; return alert;
  }

  function researchItem(post, featured) {
    var article = node("article", "lr-public-item priority-" + String(post.priority || "Medium").toLowerCase() + (featured ? " is-featured" : ""));
    article.dataset.postId = post.id; article.dataset.publishedAt = exactTime(post); article.dataset.priority = post.priority || "Medium"; article.dataset.ticker = post.ticker; article.dataset.watchlisted = post.watchlisted ? "1" : "0";
    var head = add(article, node("div", "lr-public-item-head")), identity = add(head, node("div", "lr-public-identity"));
    var ticker = add(identity, node("a", "lr-public-ticker", post.ticker)); ticker.href = String(config.stockUrlTemplate || "/stock/__TICKER__").replace("__TICKER__", encodeURIComponent(post.ticker)) ;
    add(identity, node("span", "lr-public-company", post.company_name));
    var badges = add(head, node("div", "lr-public-badges")); add(badges, node("span", "lr-catalyst", post.catalyst_type || "BREAKING")); add(badges, node("span", "lr-priority-badge", post.priority || "Medium")); add(badges, node("span", "lr-sentiment lr-" + String(post.sentiment || "Neutral").toLowerCase(), post.sentiment || "Neutral")); head.appendChild(timeNode(exactTime(post)));
    add(article, node("h2", "", post.headline)); var metrics = metricsNode(post.metrics); if (metrics) article.appendChild(metrics);
    if (!featured && post.research_notes) add(article, node("div", "lr-public-notes lr-detail-only", post.research_notes));
    if (!featured && post.tradestaar_take) { var take = add(article, node("div", "lr-public-take lr-detail-only")); add(take, node("b", "", "TRADESTAAR TAKE")); add(take, node("div", "", post.tradestaar_take)); add(take, node("small", "", "Research and AI-assisted analysis can be wrong. Verify source information before trading.")); }
    var footer = add(article, node("footer", "lr-public-footer")), source = add(footer, node("div", "lr-public-source"));
    add(source, node("span", "", post.source_name || "Tradestaar Research")); source.appendChild(document.createTextNode(" · ")); source.appendChild(timeNode(sourceTime(post)));
    if (["8-K", "10-Q", "10-K"].indexOf(post.catalyst_type) >= 0) { source.appendChild(document.createTextNode(" · ")); add(source, node("span", "", post.catalyst_type)); }
    if (post.source_url) { source.appendChild(document.createTextNode(" · ")); var link = add(source, node("a", "", "Original source ↗")); link.href = post.source_url; link.target = "_blank"; link.rel = "noopener noreferrer"; }
    var actions = add(footer, node("div", "lr-public-actions"));
    var remember = add(actions, node("a", "lr-remember", "＋ Remember")); remember.href = String(config.memoryUrlTemplate || "/research-memory?post_id=__POST_ID__").replace("__POST_ID__", encodeURIComponent(post.id));
    actions.appendChild(actionButton("save", post)); actions.appendChild(actionButton("alert", post));
    return article;
  }

  function sourceHeadlineItem(post) {
    var published = sourceTime(post), article = node("article", "lr-public-item priority-" + String(post.priority || "Medium").toLowerCase() + " is-featured");
    article.dataset.postId = post.id; article.dataset.publishedAt = published; article.dataset.priority = post.priority || "Medium"; article.dataset.ticker = post.ticker;
    var head = add(article, node("div", "lr-public-item-head")), identity = add(head, node("div", "lr-public-identity"));
    var ticker = add(identity, node("a", "lr-public-ticker", post.ticker)); ticker.href = String(config.stockUrlTemplate || "/stock/__TICKER__").replace("__TICKER__", encodeURIComponent(post.ticker));
    add(identity, node("span", "lr-public-company", post.company_name));
    var badges = add(head, node("div", "lr-public-badges")); add(badges, node("span", "lr-catalyst", "SOURCE FEED")); add(badges, node("span", "lr-priority-badge", post.catalyst_type || "BREAKING")); head.appendChild(timeNode(published));
    add(article, node("h2", "", post.headline));
    var footer = add(article, node("footer", "lr-public-footer")), source = add(footer, node("div", "lr-public-source"));
    add(source, node("span", "", post.source_name || "Market source")); source.appendChild(document.createTextNode(" · ")); source.appendChild(timeNode(published)); source.appendChild(document.createTextNode(" · "));
    var link = add(source, node("a", "", "Open and verify source ↗")); link.href = post.source_url; link.target = "_blank"; link.rel = "noopener noreferrer";
    return article;
  }

  function compareItems(left, right) {
    var sort = shell.dataset.sort || "newest";
    if (sort === "priority") { var leftRank = priorityRank[left.dataset.priority], rightRank = priorityRank[right.dataset.priority]; var rank = (leftRank === undefined ? 9 : leftRank) - (rightRank === undefined ? 9 : rightRank); if (rank) return rank; }
    if (sort === "watchlist") { var watched = Number(right.dataset.watchlisted || 0) - Number(left.dataset.watchlisted || 0); if (watched) return watched; }
    return String(right.dataset.publishedAt || "").localeCompare(String(left.dataset.publishedAt || ""));
  }
  function sortContainer(container) { Array.from(container.querySelectorAll(".lr-public-item")).sort(compareItems).forEach(function (item) { container.appendChild(item); }); }
  function removeEmpty(container) { var empty = container.querySelector(".lr-public-state"); if (empty) empty.remove(); }
  function updateCounts() { var count = feed.querySelectorAll(".lr-public-item").length, featured = featuredFeed.querySelectorAll(".lr-public-item").length; document.getElementById("feed-count").textContent = count + (count === 1 ? " result" : " results"); document.getElementById("featured-count").textContent = featured + " live"; }
  function insertPost(post) {
    if (feed.querySelector('[data-post-id="' + CSS.escape(String(post.id)) + '"]')) return false;
    removeEmpty(feed); feed.appendChild(researchItem(post, false)); sortContainer(feed);
    updateCounts(); refreshTimes(); return true;
  }
  /* ---- The search strip: one box, quick picks, filters apply on change ---- */
  (function searchStrip() {
    var form = document.getElementById("lr-cmd"); if (!form) return;
    var q = document.getElementById("lr-q"), hidden = form.querySelector('input[name="ticker"]'), chip = form.querySelector(".lr-chip.is-active");
    var WORDS = /^(news|earnings|guidance|upgrade|downgrade|dividend|buyback|ipo|merger|acquisition|layoffs|ai|cloud|chips?|banks?|energy|oil|fed|rates|inflation|now|all|it|on|a|for|are|be|so|go|see|big|cash|sec|filings?|insider|analyst|beat|miss|sales?|deal|tech|growth|value|price|target|report|results|data|ceo|cfo)$/i;
    // Typing another company while one is selected switches company instead of searching inside it.
    form.addEventListener("submit", function () {
      var v = (q.value || "").trim();
      if (hidden && v && (/^\$/.test(v) || (/^[A-Za-z][A-Za-z.\-]{0,5}$/.test(v) && !WORDS.test(v)) || /^[A-Za-z][A-Za-z&.' -]{3,}$/.test(v) && v.split(/\s+/).length <= 3 && !WORDS.test(v.split(/\s+/)[0]))) {
        if (v.toUpperCase().replace(/^\$/, "") !== hidden.value) hidden.disabled = true;
      }
      var lit = form.querySelector('input[name="literal"]'); if (lit && !v) lit.disabled = true;
    });
    form.querySelectorAll("select, .lr-toggle input").forEach(function (el) { el.addEventListener("change", function () { form.requestSubmit ? form.requestSubmit() : form.submit(); }); });
    if (chip) q.addEventListener("keydown", function (ev) { if (ev.key === "Backspace" && !q.value) { location.href = chip.getAttribute("href"); } });
    // Quick picks: recent companies from the app-wide search, then watchlist names.
    var box = document.getElementById("lr-quick"), seen = {}, picks = [];
    var current = hidden ? hidden.value : "";
    var recents = [];
    try { recents = (window.__wsRecent && window.__wsRecent.list()) || []; } catch (_e) { recents = []; }
    if (current && window.__wsRecent) { try { window.__wsRecent.remember(current); } catch (_e) {} }
    recents.map(function (r) { return r.s; }).concat(config.watchlistTickers || []).forEach(function (t) {
      t = String(t || "").toUpperCase(); if (t && t !== current && !seen[t] && picks.length < 8) { seen[t] = 1; picks.push(t); }
    });
    if (!box) return;
    if (!picks.length) { box.appendChild(node("span", "lr-cmd-tip", "Tip: type a ticker or company to see everything about it.")); return; }
    box.appendChild(node("span", "lr-cmd-label", current ? "Switch to" : "Recent"));
    picks.forEach(function (t) {
      var u = new URL(location.href); ["q", "typed", "literal", "ticker"].forEach(function (k) { u.searchParams.delete(k); }); u.searchParams.set("ticker", t);
      var a = node("a", "lr-chip", t); a.href = u.pathname + u.search; box.appendChild(a);
    });
  }());

  /* ---- One company: a hero strip, an activity timeline and the context beside it ---- */
  function money(v) { var a = Math.abs(v || 0); return (v < 0 ? "-$" : "$") + (a >= 1e9 ? (a / 1e9).toFixed(1) + "B" : a >= 1e6 ? (a / 1e6).toFixed(1) + "M" : a >= 1e3 ? (a / 1e3).toFixed(0) + "K" : a.toFixed(0)); }
  function day(s) { var d = new Date(String(s || "").slice(0, 10) + "T12:00:00"); return isNaN(d) ? null : d; }
  function fmtDay(s, withYear) { var d = day(s); return d ? d.toLocaleDateString(undefined, withYear ? {month: "short", day: "numeric", year: "numeric"} : {month: "short", day: "numeric"}) : ""; }
  function el(tag, cls, kids) { var n = node(tag, cls); (kids || []).forEach(function (k) { if (k == null) return; n.appendChild(typeof k === "string" ? document.createTextNode(k) : k); }); return n; }
  function ext(text, href) { var a = node("a", "lr-snap-ext", text); a.href = href; a.target = "_blank"; a.rel = "noopener"; return a; }
  function isBuy(r) { return String(r.side || "").toLowerCase().charAt(0) === "b"; }
  function ownerKey(name) { return String(name || "").replace(/[.,]/g, "").split(/\s+/).slice(0, 2).join(" ").toLowerCase(); }

  function tile(cls, label, big, sub, extra) {
    return el("div", "lr-snap-tile " + (cls || ""), [node("span", "lr-snap-tile-label", label), big, sub ? node("span", "lr-snap-tile-sub", sub) : null, extra || null]);
  }
  function heroTiles(d) {
    var tiles = [], rc = d.report_card || {}, e = d.earnings || {}, an = d.analysts || {}, ins = d.insiders || {};
    // The app's grade, as a ring.
    if (rc.available) {
      var tier = /[AB]/.test(rc.grade) ? "good" : rc.grade === "C" ? "ok" : "weak";
      var ring = el("div", "lr-snap-grade is-" + tier, [node("b", "", rc.grade)]);
      tiles.push(tile("is-grade", "Quality grade", ring, (rc.label || "") + ((rc.red_flags || []).length ? " · " + rc.red_flags.length + " red flag" + (rc.red_flags.length > 1 ? "s" : "") : "")));
    } else tiles.push(tile("is-muted", "Quality grade", node("b", "lr-snap-tile-big", "—"), rc.reason || "Not graded yet"));
    // Earnings countdown.
    if (e.available && e.next) {
      var days = Math.round((day(e.next.event_date) - new Date()) / 864e5);
      var big = el("b", "lr-snap-tile-big", [days > 0 ? String(days) : days === 0 ? "Today" : "—", days > 0 ? node("small", "", days === 1 ? " day" : " days") : null]);
      tiles.push(tile("is-earn", "Next earnings", big, fmtDay(e.next.event_date, true) + (e.next.eps_est != null ? " · EPS est $" + Number(e.next.eps_est).toFixed(2) : "")));
    } else tiles.push(tile("is-muted", "Next earnings", node("b", "lr-snap-tile-big", "TBA"), e.last ? "Last: " + (e.last.fiscal_label || "") + " on " + fmtDay(e.last.event_date) : "Date not announced"));
    // Analysts.
    if (an.available && an.total) {
      var bull = an.strongBuy + an.buy, bear = an.sell + an.strongSell, pct = Math.round(bull / an.total * 100);
      var bar = node("div", "lr-snap-bar"); [["buy", bull], ["hold", an.hold], ["sell", bear]].forEach(function (p) { var s = node("span", "is-" + p[0]); s.style.flex = String(p[1] || 0); bar.appendChild(s); });
      tiles.push(tile("is-analyst", "Analysts", el("b", "lr-snap-tile-big", [pct + "%", node("small", "", " buy")]), bull + " buy · " + an.hold + " hold · " + bear + " sell", bar));
    } else tiles.push(tile("is-muted", "Analysts", node("b", "lr-snap-tile-big", "—"), an.reason === "rate-limited" ? "Busy right now — try again shortly" : "No ratings available"));
    // Insiders, net.
    if (ins.available) {
      var net = (ins.buy_value || 0) - (ins.sell_value || 0), n = (ins.rows || []).length;
      var planned = (ins.rows || []).filter(function (r) { return r.planned_10b5_1; }).length;
      tiles.push(tile(net < 0 ? "is-sell" : net > 0 ? "is-buy" : "is-muted", "Insiders · " + (ins.days || 90) + "d",
        node("b", "lr-snap-tile-big", n ? (net > 0 ? "+" : net < 0 ? "−" : "") + money(Math.abs(net)).replace("-", "") : "Quiet"),
        n ? (net < 0 ? "Net selling" : net > 0 ? "Net buying" : "Even") + " · " + n + " trade" + (n > 1 ? "s" : "") + (planned ? " · " + planned + " pre-planned" : "") : "No insider trades"));
    } else tiles.push(tile("is-muted", "Insiders", node("b", "lr-snap-tile-big", "—"), "Not available right now"));
    return el("div", "lr-snap-tiles", tiles);
  }

  function timelineItems(d) {
    var items = [], f = d.filings || {}, ins = d.insiders || {}, e = d.earnings || {};
    (f.rows || []).forEach(function (r) { items.push({kind: r.earnings ? "earnings" : "filing", date: r.filed, title: r.label, tag: r.form, url: r.url}); });
    (ins.rows || []).forEach(function (r) {
      items.push({kind: isBuy(r) ? "buy" : "sell", date: r.trade_date, title: (isBuy(r) ? "Bought " : "Sold ") + money(r.value),
                  sub: (r.owner || "") + (r.role ? " · " + r.role : "") + (r.planned_10b5_1 ? " · pre-planned" : ""), tag: "Form 4", url: r.source_url});
    });
    items.sort(function (a, b) { return String(b.date).localeCompare(String(a.date)); });
    if (e.available && e.next) items.unshift({kind: "upcoming", date: e.next.event_date, title: "Earnings report" + (e.next.session && e.next.session !== "TBD" ? " (" + e.next.session + ")" : ""),
      sub: (e.next.eps_est != null ? "EPS est $" + Number(e.next.eps_est).toFixed(2) : "") + (e.next.rev_est ? " · revenue est " + money(e.next.rev_est) : ""), tag: "Upcoming"});
    return items;
  }
  function timeline(d) {
    var items = timelineItems(d), wrap = node("div", "lr-snap-timeline");
    var tabs = node("div", "lr-snap-tabs"), list = node("ol", "lr-snap-events");
    var kinds = [["all", "All"], ["filing", "Filings"], ["insider", "Insiders"], ["earnings", "Earnings"]];
    function matches(it, k) { return k === "all" || (k === "insider" ? (it.kind === "buy" || it.kind === "sell") : k === "earnings" ? (it.kind === "earnings" || it.kind === "upcoming") : it.kind === k); }
    function draw(k) {
      list.replaceChildren(); var month = "";
      var shown = items.filter(function (it) { return matches(it, k); });
      if (!shown.length) list.appendChild(node("li", "lr-snap-none", "Nothing here in the last 90 days."));
      shown.forEach(function (it) {
        var m = it.kind === "upcoming" ? "Coming up" : (day(it.date) ? day(it.date).toLocaleDateString(undefined, {month: "long", year: "numeric"}) : "");
        if (m !== month) { month = m; list.appendChild(node("li", "lr-snap-month", m)); }
        var li = el("li", "lr-snap-event is-" + it.kind, [
          node("span", "lr-snap-dot"),
          node("time", "lr-snap-when", fmtDay(it.date)),
          el("div", "lr-snap-what", [el("b", "", [it.title]), it.sub ? node("small", "", it.sub) : null]),
          el("span", "lr-snap-tag", [it.url ? ext(it.tag + " ↗", it.url) : node("span", "", it.tag)])
        ]);
        list.appendChild(li);
      });
    }
    kinds.forEach(function (k) {
      var count = items.filter(function (it) { return matches(it, k[0]); }).length;
      var b = el("button", "", [k[1], node("i", "", String(count))]); b.type = "button"; b.dataset.k = k[0];
      b.setAttribute("aria-pressed", k[0] === "all" ? "true" : "false");
      b.addEventListener("click", function () { tabs.querySelectorAll("button").forEach(function (x) { x.setAttribute("aria-pressed", x === b ? "true" : "false"); }); draw(k[0]); });
      tabs.appendChild(b);
    });
    wrap.appendChild(el("div", "lr-snap-sec-head", [node("h3", "", "Activity"), tabs]));
    wrap.appendChild(list); draw("all");
    return wrap;
  }
  function sideNotes(d) {
    var side = node("aside", "lr-snap-side"), rc = d.report_card || {}, ins = d.insiders || {};
    if (rc.available) {
      var card = el("div", "lr-snap-note", [node("h3", "", "What the report card says"), node("p", "", rc.headline || "")]);
      (rc.red_flags || []).forEach(function (f) { card.appendChild(node("p", "lr-snap-flag", "⚑ " + f)); });
      var a = node("a", "lr-snap-more", "Open the report card →"); a.href = d.thesis_url; card.appendChild(a);
      side.appendChild(card);
    }
    if (ins.available && (ins.rows || []).length) {
      var groups = {};
      ins.rows.forEach(function (r) {
        var k = ownerKey(r.owner); var g = groups[k] || (groups[k] = {name: String(r.owner || "").split(/\s+/).slice(0, 2).join(" ").replace(/[,.;]+$/, ""), role: r.role, sold: 0, bought: 0, filers: {}});
        g.filers[r.owner] = 1; if (isBuy(r)) g.bought += r.value || 0; else g.sold += r.value || 0;
      });
      var top = Object.keys(groups).map(function (k) { return groups[k]; }).sort(function (a, b) { return (b.sold + b.bought) - (a.sold + a.bought); }).slice(0, 4);
      var max = Math.max.apply(null, top.map(function (g) { return g.sold + g.bought; }).concat([1]));
      var who = el("div", "lr-snap-note", [node("h3", "", "Who's trading")]);
      top.forEach(function (g) {
        var n = Object.keys(g.filers).length, total = g.sold + g.bought;
        var bar = node("span", "lr-snap-whobar " + (g.bought > g.sold ? "is-buy" : "is-sell")); bar.style.width = Math.max(6, Math.round(total / max * 100)) + "%";
        who.appendChild(el("div", "lr-snap-who", [
          el("div", "lr-snap-who-top", [node("b", "", g.name + (n > 1 ? " (" + n + " filers)" : "")), node("span", g.bought > g.sold ? "is-buy" : "is-sell", (g.bought > g.sold ? "+" : "−") + money(total).replace("-", ""))]),
          bar, node("small", "", g.role || "")]));
      });
      if (top.some(function (g) { return /10%/.test(g.role || ""); }))
        who.appendChild(node("p", "lr-snap-hint", "10% owners are big outside investors (often funds); their selling says less about the business than an executive's."));
      side.appendChild(who);
    }
    return side;
  }
  function renderSnapshot(box, d) {
    var hero = el("header", "lr-snap-hero", [
      el("div", "lr-snap-id", [el("b", "lr-snap-ticker", [d.ticker]), node("span", "lr-snap-name", d.company && d.company !== d.ticker ? d.company : "")]),
      (function () { var a = node("a", "lr-snap-open", "Full company page →"); a.href = d.thesis_url; return a; }())
    ]);
    hero.querySelector(".lr-snap-ticker").setAttribute("data-tk-logo", d.ticker);
    box.replaceChildren(hero, heroTiles(d), el("div", "lr-snap-body", [timeline(d), sideNotes(d)]));
  }
  (function loadSnapshot() {
    var sec = document.getElementById("lr-snapshot"), box = document.getElementById("lr-snapshot-body");
    if (!sec || !box) return;
    fetch("/api/live-research/snapshot/" + encodeURIComponent(sec.dataset.ticker), {headers: {Accept: "application/json"}})
      .then(function (r) { return r.json(); })
      .then(function (d) { if (d && d.ok) renderSnapshot(box, d); else box.replaceChildren(node("div", "lr-public-state", (d && d.error) || "Company details unavailable right now.")); })
      .catch(function () { box.replaceChildren(node("div", "lr-public-state", "Company details unavailable right now.")); });
  }());

  function renderHeadlines(headlines, meta) {
    meta = meta || {};
    featuredFeed.replaceChildren();
    if (meta.note) featuredFeed.appendChild(node("p", "lr-public-state lr-featured-note", meta.note));
    (headlines || []).forEach(function (post) { featuredFeed.appendChild(sourceHeadlineItem(post)); });
    if (!headlines || !headlines.length) {
      if (meta.ticker) {
        var empty = node("div", "lr-public-state lr-featured-empty", "No headlines or SEC filings for " + meta.ticker + " in the last 30 days. ");
        if (meta.sec_url) { var a = node("a", "", "See all of " + meta.ticker + "’s SEC filings →"); a.href = meta.sec_url; a.target = "_blank"; a.rel = "noopener"; empty.appendChild(a); }
        featuredFeed.appendChild(empty);
      } else featuredFeed.appendChild(node("div", "lr-public-state lr-featured-empty", "No fresh source headlines in the last 24 hours."));
    }
    updateCounts(); refreshTimes();
  }
  function newestCursor() { var value = ""; document.querySelectorAll(".lr-public-feed .lr-public-item[data-published-at]").forEach(function (item) { if ((item.dataset.publishedAt || "") > value) value = item.dataset.publishedAt; }); return value; }
  function setMessage(text, kind) { if (!text) { feedMessage.hidden = true; feedMessage.textContent = ""; return; } feedMessage.hidden = false; feedMessage.className = "lr-public-message " + (kind || ""); feedMessage.textContent = text; }

  function refreshIncremental() {
    var query = new URLSearchParams(location.search); query.set("since", cursor || newestCursor()); query.delete("view");
    liveState.textContent = "● Checking";
    fetch("/api/live-research/updates?" + query.toString(), {headers: {Accept: "application/json"}}).then(function (response) { return response.json().then(function (payload) { if (!response.ok) throw new Error(payload.error || "Update failed"); return payload; }); }).then(function (payload) {
      failures = 0; if (payload.alert_prefs) Object.assign(config.alertPrefs, payload.alert_prefs); var inserted = 0; (payload.posts || []).forEach(function (post) { if (insertPost(post)) inserted += 1; }); if (payload.cursor) cursor = payload.cursor; else cursor = newestCursor();
      liveState.textContent = "● Live"; setMessage(inserted ? inserted + " new published update" + (inserted === 1 ? "" : "s") + " added." : "", inserted ? "is-success" : "");
    }).catch(function () { failures += 1; liveState.textContent = "● REST fallback"; if (failures > 1) setMessage("Live updates are temporarily unavailable. The feed will retry automatically.", "is-error"); });
  }
  function refreshHeadlines() {
    var query = new URLSearchParams(location.search); query.delete("saved"); query.delete("sort"); query.delete("view"); query.set("limit", "12");
    fetch("/api/live-research/headlines?" + query.toString(), {headers: {Accept: "application/json"}}).then(function (response) { return response.json().then(function (payload) { if (!response.ok) throw new Error(payload.error || "Headline update failed"); return payload; }); }).then(function (payload) { renderHeadlines(payload.headlines || [], payload); }).catch(function () { /* Keep the last known headline set until the next poll. */ });
  }
  function refreshAll() { refreshIncremental(); refreshHeadlines(); }
  function startPolling() { if (!pollTimer) pollTimer = setInterval(refreshAll, 15000); }
  function stopPolling() { if (pollTimer) { clearInterval(pollTimer); pollTimer = null; } }
  function startRealtime() {
    if (!feed) return; cursor = newestCursor(); refreshTimes(); refreshHeadlines(); startPolling();
    if (typeof window._wsConnect === "function") { window._wsConnect("/ws/live-research", function (message) { if (message && message.type === "research.published") refreshIncremental(); }); statusTimer = setInterval(function () { if (window._wsGetStatus && window._wsGetStatus() === "live") { stopPolling(); liveState.textContent = "● Live"; } else { startPolling(); liveState.textContent = "● REST fallback"; } }, 3000); }
  }

  function setView(view) { if (["compact", "detailed"].indexOf(view) < 0) view = "detailed"; shell.dataset.view = view; document.getElementById("feed-view-input").value = view; document.querySelectorAll(".lr-view-toggle button").forEach(function (button) { button.setAttribute("aria-pressed", button.dataset.view === view ? "true" : "false"); }); var url = new URL(location.href); url.searchParams.set("view", view); history.replaceState({}, "", url); try { localStorage.setItem("tradestaar-research-view", view); } catch (_error) {} }
  document.querySelectorAll(".lr-view-toggle button").forEach(function (button) { button.onclick = function () { setView(button.dataset.view); }; });
  var initialView = config.view; if (!new URLSearchParams(location.search).has("view")) { try { initialView = localStorage.getItem("tradestaar-research-view") || initialView; } catch (_error) {} } setView(initialView);

  document.addEventListener("click", function (event) {
    var save = event.target.closest(".lr-save");
    if (save) { var saved = save.dataset.saved !== "1", postId = save.closest(".lr-public-item").dataset.postId; api("/api/live-research/posts/" + encodeURIComponent(postId) + "/bookmark", "POST", {saved: saved}).then(function () { document.querySelectorAll('.lr-public-item[data-post-id="' + CSS.escape(postId) + '"] .lr-save').forEach(function (button) { button.dataset.saved = saved ? "1" : "0"; button.classList.toggle("is-saved", saved); button.textContent = saved ? "★ Saved" : "☆ Save"; }); }).catch(function (error) { setMessage(error.message, "is-error"); }); return; }
    var alert = event.target.closest(".lr-alert");
    if (alert) { var enabled = alert.dataset.enabled !== "1", ticker = alert.dataset.ticker; api("/api/live-research/alerts/" + encodeURIComponent(ticker), "PUT", {enabled: enabled}).then(function () { config.alertPrefs[ticker] = enabled; document.querySelectorAll('.lr-alert[data-ticker="' + CSS.escape(ticker) + '"]').forEach(function (button) { button.dataset.enabled = enabled ? "1" : "0"; button.classList.toggle("is-on", enabled); button.textContent = enabled ? "🔔 Alert on" : "🔕 Alert"; }); }).catch(function (error) { setMessage(error.message, "is-error"); }); }
  });
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", startRealtime); else startRealtime();
}());
