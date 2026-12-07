"""Red Alert: breaking news on the stocks you own and follow.

A story is BREAKING when at least two of three signals agree:

  event     the headline names a market-moving event (a deal made or called
            off, a CEO out, a guidance cut, an FDA decision, a halt, a probe)
  price     a ticker in the story is moving hard: 4%+ on the day, or 3%+
            since the headline first appeared
  sources   two or more outlets carry the same story within 30 minutes

One signal alone is ordinary news: a headline with a big word and no price
reaction, or a big move on a story only one outlet has. Two is the moment a
trader wants to know now.

Breaking stories are stored (for the red strip and the story card), sent to
the inbox of everyone who follows or holds a ticker in them, and pushed to
their phones. A held stock moving 5%+ with no headline at all gets its own
heads-up, so a move never lands unexplained.

    consider(stories, ...)   score a batch of stories, record + alert breaking
    recent(hours)            breaking stories for the strip, newest first
    get(story_id)            one story for the card
    run_once()               the 60-second loop body (wire + movers)
"""
from __future__ import annotations

import hashlib
import json
import logging
import re
import threading
import time
from datetime import datetime, timedelta, timezone

logger = logging.getLogger(__name__)

FRESH = timedelta(hours=3)          # older stories are history, not breaking
SAME_STORY_WINDOW = timedelta(minutes=30)
DAY_MOVE = 4.0                      # % on the day
SINCE_MOVE = 3.0                    # % since the headline first appeared
NO_HEADLINE_MOVE = 5.0              # % for "moving with no headline"
STRIP_HOURS = 6

# (pattern, label). Order matters only for the label shown.
EVENTS = [
    (r"\b(end(s|ed)?|call(s|ed)? off|terminat\w*|scrap(s|ped)?|walk(s|ed)? away from|abandon(s|ed)?|collaps\w*)\b"
     r".{0,40}\b(talks|deal|merger|acquisition|takeover|bid)\b", "Deal off"),
    (r"\b(talks|deal|merger)\b.{0,30}\b(collapse\w*|fall(s)? apart|fell apart|end(s|ed)?|off)\b", "Deal off"),
    (r"\b(merg(e|er|es|ing)|acquisition|acquir(e|es|ed|ing)|buyout|takeover|tender offer|to buy)\b", "Deal"),
    (r"\b(bankrupt\w*|chapter 11|insolven\w*|default(s|ed)? on)\b", "Bankruptcy"),
    (r"\b(trading halt|halted|suspend(s|ed)? trading|delist\w*)\b", "Halt"),
    (r"\bfda\b.{0,30}\b(approv\w*|reject\w*|clear\w*|complete response|refus\w*)\b", "FDA"),
    (r"\b(recall(s|ed)?)\b", "Recall"),
    (r"\b(sec|doj|ftc|justice department)\b.{0,30}\b(probe|investigat\w*|charg\w*|su(e|es|ed|ing)|lawsuit|subpoena)\b"
     r"|\b(antitrust|indict\w*|fraud)\b", "Legal"),
    (r"\b(resign\w*|steps? down|stepping down|ousted|fired|depart\w*|exit(s)?)\b.{0,40}\b(ceo|cfo|chief|chair\w*)\b"
     r"|\b(ceo|cfo|chief executive|chair\w*)\b.{0,40}\b(resign\w*|steps? down|ousted|fired|depart\w*|exit(s)?)\b",
     "Leadership"),
    (r"\b(cut(s)?|lower(s|ed)?|slash\w*|withdraw\w*|pull(s|ed)?)\b.{0,25}\b(guidance|outlook|forecast)\b"
     r"|\b(guidance|outlook|forecast)\b.{0,15}\b(cut|lowered|slashed|withdrawn)\b|\bprofit warning\b", "Guidance cut"),
    (r"\b(rais(e|es|ed)|lift(s|ed)?|boost(s|ed)?)\b.{0,25}\b(guidance|outlook|forecast)\b", "Guidance raise"),
    (r"\b(downgrad\w*|upgrad\w*)\b", "Rating"),
    (r"\b(data breach|cyberattack|hack(ed)?|outage)\b", "Incident"),
    (r"\b(short seller|short report)\b", "Short report"),
    (r"\b(stock split|special dividend|buyback of \$?\d)", "Capital"),
]
_EVENTS = [(re.compile(p, re.I), label) for p, label in EVENTS]

# Company names that headlines use in place of tickers. The story's own ticker
# tags come first; these catch "Tesla, SpaceX call off..." with no tags.
ALIASES = {
    "tesla": "TSLA", "spacex": "SPCX", "nvidia": "NVDA", "apple": "AAPL", "microsoft": "MSFT",
    "amazon": "AMZN", "alphabet": "GOOGL", "google": "GOOGL", "meta platforms": "META",
    "netflix": "NFLX", "broadcom": "AVGO", "intel": "INTC", "palantir": "PLTR",
    "coinbase": "COIN", "coreweave": "CRWV", "autodesk": "ADSK", "arista": "ANET",
    "sk hynix": "SKHY", "kla corp": "KLAC", "tsmc": "TSM", "taiwan semiconductor": "TSM",
    "salesforce": "CRM", "oracle": "ORCL", "micron": "MU", "sandisk": "SNDK",
    "berkshire": "BRK.B", "jpmorgan": "JPM", "walmart": "WMT", "costco": "COST",
    "intuitive surgical": "ISRG", "coherent": "COHR", "marvell": "MRVL", "qualcomm": "QCOM",
}
_ALIAS = [(re.compile(r"\b" + re.escape(name) + r"\b", re.I), t) for name, t in ALIASES.items()]
_STOP = {"CEO", "CFO", "SEC", "FDA", "DOJ", "FTC", "USA", "AI", "IPO", "ETF", "GDP", "CPI", "FED",
         "EPS", "THE", "AND", "FOR", "NEW", "US", "UK", "EU", "IT", "ON", "A", "AN", "ARE", "ALL"}

_SEEN: dict[str, dict] = {}         # story key -> {"at": epoch, "base": {T: price}}
_SEEN_LOCK = threading.Lock()


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _parse(ts) -> datetime | None:
    if not ts:
        return None
    try:
        if isinstance(ts, (int, float)):
            return datetime.fromtimestamp(float(ts), timezone.utc)
        d = datetime.fromisoformat(str(ts).replace("Z", "+00:00"))
        return d if d.tzinfo else d.replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        return None


_WORD = re.compile(r"[a-z0-9]+")
_FILLER = {"the", "a", "an", "of", "to", "in", "on", "for", "and", "after", "as", "with", "its", "at",
           "by", "is", "are", "be", "from", "over", "says", "said", "report", "reports", "stock", "shares"}


def _words(text: str) -> set[str]:
    return {w for w in _WORD.findall(str(text or "").lower()) if w not in _FILLER and len(w) > 2}


def event_of(text: str) -> str | None:
    for rx, label in _EVENTS:
        if rx.search(text or ""):
            return label
    return None


def tickers_in(story: dict, known: set[str] | None = None) -> list[str]:
    """Every ticker a story is about: its own tags, then names and symbols in
    the headline that match a known (followed or held) ticker or an alias."""
    out: list[str] = []

    def put(t):
        t = str(t or "").upper().strip()
        if t and t != "MARKET" and t not in out:
            out.append(t)
    for t in story.get("tickers") or []:
        put(t)
    put(story.get("ticker"))
    # Headline only: summaries name other companies in passing ("unlike
    # Tesla, ..."), which would alert the wrong holders.
    text = str(story.get("headline") or "")
    for rx, t in _ALIAS:
        if rx.search(text):
            put(t)
    for sym in re.findall(r"\(([A-Z]{1,5}(?:\.[A-Z])?)\)|\$([A-Z]{1,5})\b|\b([A-Z]{3,5})\b", text):
        s = next((x for x in sym if x), "")
        # Tagged forms ((TSLA), $TSLA) count; a bare capitalised word only
        # when it's a ticker someone follows or holds.
        if s and s not in _STOP and (sym[0] or sym[1] or s in (known or ())):
            put(s)
    return out[:6]


def story_id(story: dict) -> str:
    return hashlib.sha1(" ".join(sorted(_words(story.get("headline"))))[:200].encode()).hexdigest()[:16]


def _same_story(a: dict, b: dict) -> bool:
    wa, wb = _words(a.get("headline")), _words(b.get("headline"))
    if not wa or not wb:
        return False
    overlap = len(wa & wb) / max(1, min(len(wa), len(wb)))
    ta, tb = set(a.get("_tickers") or []), set(b.get("_tickers") or [])
    ta_tb = bool(ta & tb) or (not ta and not tb)
    pa, pb = _parse(a.get("published_at")), _parse(b.get("published_at"))
    close = pa is None or pb is None or abs(pa - pb) <= SAME_STORY_WINDOW
    return close and ta_tb and overlap >= 0.5


def cluster(stories: list[dict]) -> list[list[dict]]:
    groups: list[list[dict]] = []
    for s in stories:
        for g in groups:
            if any(_same_story(s, x) for x in g):
                g.append(s)
                break
        else:
            groups.append([s])
    return groups


def _pct(a, b):
    try:
        return (float(a) / float(b) - 1) * 100 if a and b else None
    except (TypeError, ValueError, ZeroDivisionError):
        return None


def evaluate(stories: list[dict], *, quotes: dict, now: datetime, known: set[str] | None = None) -> list[dict]:
    """Score stories; return one dict per breaking story (lead story of its cluster)."""
    fresh = []
    for s in stories or []:
        ts = _parse(s.get("published_at"))
        if not s.get("headline") or not ts or now - ts > FRESH or ts - now > timedelta(minutes=10):
            continue
        s = dict(s)
        s["_tickers"] = tickers_in(s, known)
        fresh.append(s)
    out = []
    for group in cluster(fresh):
        group.sort(key=lambda s: _parse(s.get("published_at")))
        lead = group[0]
        tickers: list[str] = []
        for s in group:
            for t in s["_tickers"]:
                if t not in tickers:
                    tickers.append(t)
        sources = sorted({str(s.get("source") or s.get("provider") or "").strip() for s in group} - {""})
        sid = story_id(lead)
        with _SEEN_LOCK:
            seen = _SEEN.setdefault(sid, {"at": time.time(), "base": {}})
            for t in tickers:
                p = (quotes.get(t) or {}).get("price")
                if p and t not in seen["base"]:
                    seen["base"][t] = float(p)
            base = dict(seen["base"])
        moves = {}
        for t in tickers:
            q = quotes.get(t) or {}
            day = q.get("change_pct")
            if day is None:
                day = _pct(q.get("price"), q.get("prev_close"))
            moves[t] = {"price": q.get("price"), "day_pct": day, "since_pct": _pct(q.get("price"), base.get(t))}
        event = next((e for e in (event_of(f"{s.get('headline')} {str(s.get('summary') or '')[:200]}")
                                  for s in group) if e), None)
        mover = next((t for t, m in moves.items()
                      if (m["day_pct"] is not None and abs(m["day_pct"]) >= DAY_MOVE)
                      or (m["since_pct"] is not None and abs(m["since_pct"]) >= SINCE_MOVE)), None)
        reasons = []
        if event:
            reasons.append({"key": "event", "text": event})
        if mover:
            m = moves[mover]
            pct = m["since_pct"] if m["since_pct"] is not None and abs(m["since_pct"]) >= SINCE_MOVE else m["day_pct"]
            reasons.append({"key": "price", "text": f"{mover} {pct:+.1f}%"})
        if len(sources) >= 2:
            reasons.append({"key": "sources", "text": f"{len(sources)} sources"})
        if len(reasons) < 2:
            continue
        out.append({
            "id": sid, "headline": lead["headline"], "summary": " ".join(str(lead.get("summary") or "").split())[:600],
            "source": lead.get("source") or "", "sources": sources, "url": lead.get("url") or "",
            "tickers": tickers, "reasons": reasons, "event": event,
            "published_at": _parse(lead.get("published_at")).isoformat(),
            "base_prices": {t: base[t] for t in tickers if t in base},
        })
    return out


# ── storage ──────────────────────────────────────────────────────────────────

def _create_tables(conn) -> None:
    conn.execute("""
        CREATE TABLE IF NOT EXISTS breaking_news (
            id TEXT PRIMARY KEY,
            headline TEXT NOT NULL,
            summary TEXT,
            source TEXT,
            sources TEXT,
            url TEXT,
            tickers TEXT,
            reasons TEXT,
            event TEXT,
            published_at TEXT,
            first_seen_at TEXT NOT NULL,
            base_prices TEXT
        )
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_breaking_news_seen ON breaking_news(first_seen_at)")


def ensure_tables(conn) -> None:
    from database import ensure_schema
    ensure_schema(conn, "breaking_news", ["breaking_news", "idx_breaking_news_seen"], _create_tables)


def _row(r) -> dict:
    d = dict(r)
    for k in ("sources", "tickers", "reasons", "base_prices"):
        try:
            d[k] = json.loads(d.get(k) or ("{}" if k == "base_prices" else "[]"))
        except (TypeError, ValueError):
            d[k] = {} if k == "base_prices" else []
    return d


def save(story: dict, conn, now: datetime) -> bool:
    """Store a breaking story. True only the first time (that's when we alert);
    later sightings refresh its sources, tickers and reasons."""
    ensure_tables(conn)
    old = conn.execute("SELECT * FROM breaking_news WHERE id=?", (story["id"],)).fetchone()
    if old:
        old = _row(old)
        sources = sorted(set(old["sources"]) | set(story["sources"]))
        tickers = old["tickers"] + [t for t in story["tickers"] if t not in old["tickers"]]
        keys = {r["key"] for r in old["reasons"]}
        reasons = old["reasons"] + [r for r in story["reasons"] if r["key"] not in keys]
        for r in reasons:
            if r["key"] == "sources":
                r["text"] = f"{len(sources)} sources"
        base = dict(story.get("base_prices") or {}, **old["base_prices"])
        conn.execute("UPDATE breaking_news SET sources=?, tickers=?, reasons=?, base_prices=? WHERE id=?",
                     (json.dumps(sources), json.dumps(tickers[:6]), json.dumps(reasons), json.dumps(base), story["id"]))
        conn.commit()
        return False
    conn.execute(
        "INSERT INTO breaking_news (id,headline,summary,source,sources,url,tickers,reasons,event,published_at,"
        "first_seen_at,base_prices) VALUES (?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT (id) DO NOTHING",
        (story["id"], story["headline"][:300], story.get("summary") or "", story.get("source") or "",
         json.dumps(story["sources"]), story.get("url") or "", json.dumps(story["tickers"]),
         json.dumps(story["reasons"]), story.get("event") or "", story["published_at"], now.isoformat(),
         json.dumps(story.get("base_prices") or {})))
    conn.commit()
    return True


def recent(hours: float = STRIP_HOURS, conn=None, now: datetime | None = None) -> list[dict]:
    now = now or _now()
    owns = conn is None
    if owns:
        from database import get_db
        conn = get_db()
    try:
        ensure_tables(conn)
        rows = conn.execute("SELECT * FROM breaking_news WHERE first_seen_at >= ? ORDER BY first_seen_at DESC LIMIT 12",
                            ((now - timedelta(hours=hours)).isoformat(),)).fetchall()
        return [_row(r) for r in rows]
    finally:
        if owns:
            conn.close()


def get(sid: str, conn=None) -> dict | None:
    owns = conn is None
    if owns:
        from database import get_db
        conn = get_db()
    try:
        ensure_tables(conn)
        r = conn.execute("SELECT * FROM breaking_news WHERE id=?", (str(sid)[:32],)).fetchone()
        return _row(r) if r else None
    finally:
        if owns:
            conn.close()


# ── who follows what ─────────────────────────────────────────────────────────

_HOLD_CACHE: dict = {"at": 0.0, "data": {}}


def holdings_by_user(force: bool = False) -> dict[int, dict[str, float]]:
    """{user_id: {SYM: shares}} for the Schwab-connected owner. Cached 10 min."""
    if not force and time.time() - _HOLD_CACHE["at"] < 600:
        return _HOLD_CACHE["data"]
    data: dict[int, dict[str, float]] = {}
    try:
        from schwab import quotes_user_id
        import position_guardian
        uid = int(quotes_user_id())
        pos, _err = position_guardian.positions(uid)
        held: dict[str, float] = {}
        for p in pos or []:
            sym = str(p.get("symbol") or "").upper()
            if sym:
                try:
                    held[sym] = held.get(sym, 0.0) + float(p.get("quantity") or 0)
                except (TypeError, ValueError):
                    pass
        if held:
            data[uid] = held
    except Exception as exc:
        logger.debug("breaking holdings: %s", exc)
    _HOLD_CACHE.update(at=time.time(), data=data)
    return data


def followers(conn=None) -> dict[str, set[int]]:
    """{SYM: {user ids}} — watchlists plus holdings."""
    by: dict[str, set[int]] = {}
    try:
        import inbox_feeds
        owns = conn is None
        if owns:
            from database import get_db
            conn = get_db()
        try:
            watch = inbox_feeds.watch_by_user(conn)
        finally:
            if owns:
                conn.close()
    except Exception as exc:
        logger.debug("breaking followers: %s", exc)
        watch = {}
    for uid, tickers in watch.items():
        for t in tickers:
            by.setdefault(t, set()).add(uid)
    for uid, held in holdings_by_user().items():
        for t in held:
            by.setdefault(t, set()).add(uid)
    return by


# ── alerting ─────────────────────────────────────────────────────────────────

def _fmt_pct(v) -> str:
    return f"{v:+.1f}%" if isinstance(v, (int, float)) else ""


def alert(story: dict, by: dict[str, set[int]], *, add=None, push=None, quotes: dict | None = None) -> int:
    """Inbox + phone push for everyone following a ticker in the story."""
    import notify_inbox
    add = add or notify_inbox.add
    users: dict[int, list[str]] = {}
    for t in story["tickers"]:
        for u in by.get(t, ()):
            users.setdefault(u, []).append(t)
    quotes = quotes or {}
    sent = 0
    for uid, ts in users.items():
        moves = " · ".join(f"{t} {_fmt_pct((quotes.get(t) or {}).get('change_pct'))}".strip() for t in ts)
        why = " + ".join(r["text"] for r in story["reasons"])
        title = f"🚨 BREAKING · {' · '.join(ts)} · {story['headline']}"
        body = f"{why}. {moves}. {story.get('summary') or ''}".strip()
        url = f"/breaking/{story['id']}"
        if add("news", title, body, url=url, ticker=ts[0], severity="danger", user_id=uid,
               key=f"breaking|{story['id']}"):
            sent += 1
            try:
                if push:
                    push(uid, {"title": f"🚨 {' · '.join(ts)} — breaking", "body": story["headline"],
                               "url": url, "tag": f"breaking-{story['id']}"})
            except Exception as exc:
                logger.debug("breaking push: %s", exc)
    return sent


def _push(uid: int, payload: dict) -> None:
    import browser_push
    browser_push.send_to_user(int(uid), payload, record=False)


def _quotes(tickers) -> dict:
    try:
        import market_engine
        return market_engine.live_quotes(sorted(set(tickers))) or {}
    except Exception as exc:
        logger.debug("breaking quotes: %s", exc)
        return {}


def consider(stories: list[dict], *, now: datetime | None = None, quotes: dict | None = None,
             by: dict[str, set[int]] | None = None, conn=None, add=None, push=None) -> list[dict]:
    """Score a batch, store what's breaking, alert followers of new ones."""
    now = now or _now()
    if not stories:
        return []
    by = followers(conn) if by is None else by
    if quotes is None:
        tick = set()
        for s in stories:
            tick.update(tickers_in(s, set(by)))
        quotes = _quotes(tick)
    found = evaluate(stories, quotes=quotes, now=now, known=set(by))
    if not found:
        return []
    owns = conn is None
    if owns:
        from database import get_db
        conn = get_db()
    try:
        new = []
        for s in found:
            if save(s, conn, now):
                new.append(s)
                alert(s, by, add=add, push=_push if push is None else push, quotes=quotes)
        return new
    finally:
        if owns:
            conn.close()


def movers_without_news(*, now: datetime | None = None, holdings=None, quotes=None, news_for=None,
                        add=None) -> list[str]:
    """Held stocks moving 5%+ with no story in the last 3 hours: say so once a day."""
    import notify_inbox
    now = now or _now()
    holdings = holdings_by_user() if holdings is None else holdings
    add = add or notify_inbox.add
    if news_for is None:
        import intel_engine
        news_for = lambda t: intel_engine.fetch_ticker_news(t, limit=6)
    syms = sorted({t for h in holdings.values() for t in h})
    quotes = _quotes(syms) if quotes is None else quotes
    flagged = []
    for t in syms:
        day = (quotes.get(t) or {}).get("change_pct")
        if day is None or abs(day) < NO_HEADLINE_MOVE:
            continue
        try:
            stories = news_for(t) or []
        except Exception:
            stories = []
        if any((ts := _parse(s.get("published_at"))) and now - ts <= FRESH for s in stories):
            continue
        flagged.append(t)
        for uid, held in holdings.items():
            if t not in held:
                continue
            word = "up" if day > 0 else "down"
            add("position", f"⚠️ {t} {word} {abs(day):.1f}% — no headline yet",
                f"You hold {held[t]:g} shares. Nothing on the news wires explains this move yet. "
                "Check the chart and the filings before acting.",
                url=f"/stock/{t}", ticker=t, severity="watch", user_id=uid,
                key=f"nohead|{t}|{notify_inbox._et_day(now)}")
    return flagged


def run_once(now: datetime | None = None) -> dict:
    """One pass of the 60-second loop: the market-wide wire, then movers."""
    now = now or _now()
    out = {"breaking": 0, "movers": 0}
    try:
        import intel_engine
        wire = intel_engine.fetch_general_market_news(limit=40, max_age=55)
        out["breaking"] = len(consider(wire, now=now))
    except Exception as exc:
        logger.warning("breaking wire: %s", exc)
    try:
        out["movers"] = len(movers_without_news(now=now))
    except Exception as exc:
        logger.debug("breaking movers: %s", exc)
    with _SEEN_LOCK:
        cutoff = time.time() - FRESH.total_seconds()
        for k in [k for k, v in _SEEN.items() if v["at"] < cutoff]:
            _SEEN.pop(k, None)
    return out


def loop() -> None:
    while True:
        try:
            from background_leader import is_leader
            if is_leader():
                run_once()
        except Exception as exc:
            logger.warning("breaking loop: %s", exc)
        time.sleep(60)


# ── the story card ───────────────────────────────────────────────────────────

def card(story: dict, *, quotes: dict, held: dict[str, float] | None = None) -> dict:
    """What the card shows: each ticker's move today and since the headline,
    and what it means for shares you hold."""
    held = held or {}
    rows = []
    for t in story["tickers"]:
        q = quotes.get(t) or {}
        price, prev = q.get("price"), q.get("prev_close")
        day = q.get("change_pct")
        if day is None:
            day = _pct(price, prev)
        base = (story.get("base_prices") or {}).get(t)
        shares = held.get(t)
        impact = None
        if shares and price and prev:
            try:
                impact = round(float(shares) * (float(price) - float(prev)), 2)
            except (TypeError, ValueError):
                impact = None
        rows.append({"ticker": t, "price": price, "day_pct": day, "since_pct": _pct(price, base),
                     "base": base, "shares": shares, "impact": impact})
    return {"rows": rows, "total_impact": round(sum(r["impact"] for r in rows if r["impact"] is not None), 2)
            if any(r["impact"] is not None for r in rows) else None}
