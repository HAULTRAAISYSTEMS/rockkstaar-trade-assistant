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

  /* ---- One company: filings, insiders, earnings, analysts, report card ---- */
  function money(v) { var a = Math.abs(v || 0); return (v < 0 ? "-$" : "$") + (a >= 1e9 ? (a / 1e9).toFixed(1) + "B" : a >= 1e6 ? (a / 1e6).toFixed(1) + "M" : a >= 1e3 ? (a / 1e3).toFixed(0) + "K" : a.toFixed(0)); }
  function shortDate(s) { if (!s) return ""; var d = new Date(String(s).slice(0, 10) + "T12:00:00"); return isNaN(d) ? String(s) : d.toLocaleDateString(undefined, {month: "short", day: "numeric", year: "numeric"}); }
  function card(title, note) { var c = node("div", "lr-snap-card"); c.appendChild(node("h3", "", title)); if (note) c.appendChild(node("small", "lr-snap-note", note)); return c; }
  function unavailable(c, part) { c.appendChild(node("p", "lr-snap-empty", "Not available right now" + (part && part.reason ? " (" + part.reason + ")." : "."))); return c; }
  function link(text, href) { var a = node("a", "", text); a.href = href; a.target = "_blank"; a.rel = "noopener"; return a; }
  function renderSnapshot(box, d) {
    box.replaceChildren();
    var rc = d.report_card || {}, c = card("App's report card");
    if (rc.available) {
      c.appendChild(node("p", "lr-snap-big", "Grade " + rc.grade)); if (rc.headline) c.appendChild(node("p", "", rc.headline));
      (rc.red_flags || []).forEach(function (f) { c.appendChild(node("p", "lr-snap-flag", "⚑ " + f)); });
    } else c.appendChild(node("p", "lr-snap-empty", rc.reason || "Not graded yet."));
    var a2 = node("a", "", "Open the company page →"); a2.href = d.thesis_url; c.appendChild(a2); box.appendChild(c);

    var e = d.earnings || {}; c = card("Earnings");
    if (e.available) {
      if (e.next) c.appendChild(node("p", "lr-snap-big", "Next: " + shortDate(e.next.event_date) + (e.next.session ? " (" + e.next.session + ")" : "")));
      else c.appendChild(node("p", "", "Next date not announced yet."));
      if (e.next && e.next.eps_est != null) c.appendChild(node("p", "", "Expected EPS $" + Number(e.next.eps_est).toFixed(2) + (e.next.rev_est ? " · revenue " + money(e.next.rev_est) : "")));
      if (e.last) { var lp = node("p", "", "Last: " + (e.last.fiscal_label || "") + " reported " + shortDate(e.last.event_date) + " "); if (e.last.url) lp.appendChild(link("filing ↗", e.last.url)); c.appendChild(lp); }
    } else unavailable(c, e);
    box.appendChild(c);

    var an = d.analysts || {}; c = card("Analyst ratings", an.period ? "as of " + shortDate(an.period) : "");
    if (an.available && an.total) {
      var bull = an.strongBuy + an.buy, bear = an.sell + an.strongSell;
      c.appendChild(node("p", "lr-snap-big", bull + " buy · " + an.hold + " hold · " + bear + " sell"));
      var bar = node("div", "lr-snap-bar"); [["buy", bull], ["hold", an.hold], ["sell", bear]].forEach(function (p) { var s = node("span", "is-" + p[0]); s.style.flex = String(p[1] || 0); bar.appendChild(s); }); c.appendChild(bar);
      if (an.prev) { var pb = an.prev.strongBuy + an.prev.buy; if (pb !== bull) c.appendChild(node("p", "", (bull > pb ? "Up " : "Down ") + Math.abs(bull - pb) + " buy rating" + (Math.abs(bull - pb) === 1 ? "" : "s") + " from the month before.")); }
    } else unavailable(c, an);
    box.appendChild(c);

    var ins = d.insiders || {}; c = card("Insider trades", "last " + (ins.days || 90) + " days · SEC Form 4");
    if (ins.available && (ins.rows || []).length) {
      c.appendChild(node("p", "lr-snap-big", (ins.buy_value ? "Bought " + money(ins.buy_value) : "No buys") + " · " + (ins.sell_value ? "sold " + money(ins.sell_value) : "no sales")));
      var ul = node("ul", "lr-snap-list");
      ins.rows.slice(0, 6).forEach(function (r) {
        var li = node("li", String(r.side || "").toLowerCase().charAt(0) === "b" ? "is-buy" : "is-sell");
        li.appendChild(node("span", "", shortDate(r.trade_date)));
        li.appendChild(node("b", "", (String(r.side || "").toLowerCase().charAt(0) === "b" ? "Buy " : "Sell ") + money(r.value)));
        li.appendChild(node("span", "", (r.owner || "") + (r.role ? " · " + r.role : "") + (r.planned_10b5_1 ? " · planned sale" : "")));
        ul.appendChild(li);
      });
      c.appendChild(ul);
    } else if (ins.available) c.appendChild(node("p", "lr-snap-empty", "No insider buys or sells on file in the last " + (ins.days || 90) + " days."));
    else unavailable(c, ins);
    box.appendChild(c);

    var f = d.filings || {}; c = card("SEC filings", "last " + (f.days || 90) + " days, newest first");
    c.classList.add("is-wide");
    if (f.available && (f.rows || []).length) {
      var fl = node("ul", "lr-snap-list");
      f.rows.forEach(function (r) {
        var li = node("li", r.earnings ? "is-earnings" : "");
        li.appendChild(node("span", "", shortDate(r.filed)));
        li.appendChild(node("b", "", r.form));
        var t = node("span", "", r.label + " "); if (r.url) t.appendChild(link("open ↗", r.url)); li.appendChild(t);
        fl.appendChild(li);
      });
      c.appendChild(fl);
    } else if (f.available) c.appendChild(node("p", "lr-snap-empty", "No filings in the last " + (f.days || 90) + " days."));
    else unavailable(c, f);
    box.appendChild(c);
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
