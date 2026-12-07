/* Red Alert strip: polls /api/breaking every 60 s and shows breaking stories
   in a red crawl under the navigation. New stories pulse for 15 minutes.
   Hiding the strip hides the stories it showed; a newer story brings it back. */
(function () {
  if (window.__raInit) return;
  window.__raInit = true;
  var PULSE_MS = 15 * 60 * 1000;
  var KEY = "ra_hidden_v1";

  function hidden() {
    try { return JSON.parse(localStorage.getItem(KEY) || "[]"); } catch (e) { return []; }
  }
  function hide(ids) {
    try { localStorage.setItem(KEY, JSON.stringify(ids.concat(hidden()).slice(0, 60))); } catch (e) { /* storage blocked */ }
  }
  function ago(iso) {
    var t = Date.parse(iso);
    if (!t) return "";
    var m = Math.max(0, Math.round((Date.now() - t) / 60000));
    return m < 1 ? "just now" : m < 60 ? m + "m ago" : Math.floor(m / 60) + "h ago";
  }
  function pct(v) {
    if (v === null || v === undefined || isNaN(v)) return "";
    return (v > 0 ? "▲" : v < 0 ? "▼" : "") + Math.abs(v).toFixed(1) + "%";
  }
  function el(tag, cls, text) {
    var n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text !== undefined) n.textContent = text;
    return n;
  }
  function item(s) {
    var a = el("a", "ra-item" + (s.mine ? " is-mine" : ""));
    a.href = "/breaking/" + encodeURIComponent(s.id);
    (s.card && s.card.rows || []).forEach(function (r) {
      var t = el("span", "ra-tk " + ((r.day_pct || 0) < 0 ? "down" : (r.day_pct || 0) > 0 ? "up" : ""));
      t.appendChild(el("b", "", r.ticker));
      var p = pct(r.day_pct);
      if (p) t.appendChild(el("span", "", " " + p));
      a.appendChild(t);
    });
    a.appendChild(el("span", "ra-hl", s.headline));
    if (s.card && s.card.total_impact !== null && s.card.total_impact !== undefined) {
      var v = s.card.total_impact;
      a.appendChild(el("span", "ra-you " + (v < 0 ? "down" : "up"),
        "you " + (v < 0 ? "−$" : "+$") + Math.abs(Math.round(v)).toLocaleString()));
    }
    a.appendChild(el("span", "ra-ago", ago(s.first_seen_at || s.published_at)));
    return a;
  }
  function render(stories) {
    var strip = document.getElementById("ra-strip");
    var track = document.getElementById("ra-strip-track");
    if (!strip || !track) return;
    var hid = hidden();
    var show = stories.filter(function (s) { return hid.indexOf(s.id) < 0; });
    // Followed / held stories first.
    show.sort(function (a, b) { return (b.mine ? 1 : 0) - (a.mine ? 1 : 0); });
    track.textContent = "";
    if (!show.length) { strip.hidden = true; return; }
    show.forEach(function (s) { track.appendChild(item(s)); });
    var newest = Math.max.apply(null, show.map(function (s) { return Date.parse(s.first_seen_at || s.published_at) || 0; }));
    strip.classList.toggle("is-hot", Date.now() - newest < PULSE_MS);
    // Scroll only when it overflows; duplicate for a seamless loop.
    strip.hidden = false;
    var view = strip.querySelector(".ra-strip-view");
    var moving = view && track.scrollWidth > view.clientWidth + 4;
    if (moving) show.forEach(function (s) { var c = item(s); c.setAttribute("aria-hidden", "true"); c.tabIndex = -1; track.appendChild(c); });
    track.classList.toggle("is-moving", !!moving);
    strip.dataset.ids = show.map(function (s) { return s.id; }).join(",");
  }
  function poll() {
    fetch("/api/breaking", { credentials: "same-origin", headers: { Accept: "application/json" } })
      .then(function (r) { return r.ok ? r.json() : { stories: [] }; })
      .then(function (d) { render(d.stories || []); })
      .catch(function () { /* offline: keep what's shown */ });
  }
  function start() {
    var x = document.getElementById("ra-strip-x");
    if (x) x.addEventListener("click", function () {
      var strip = document.getElementById("ra-strip");
      hide(((strip && strip.dataset.ids) || "").split(",").filter(Boolean));
      if (strip) strip.hidden = true;
    });
    document.querySelectorAll("[data-ra-ago]").forEach(function (t) {
      var a = ago(t.getAttribute("datetime"));
      if (a) t.textContent = a;
    });
    if (!document.getElementById("ra-strip")) return;
    poll();
    setInterval(function () { if (!document.hidden) poll(); }, 60000);
    document.addEventListener("visibilitychange", function () { if (!document.hidden) poll(); });
  }
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", start);
  else start();
})();
