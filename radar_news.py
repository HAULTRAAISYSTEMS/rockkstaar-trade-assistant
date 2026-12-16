"""Radar breaking news: market-wide, real-time, scored before the stock moves.

Source: Benzinga's newswire through Alpaca's News API — the WebSocket stream
(wss://stream.data.alpaca.markets/v1beta1/news, every story as it is
published) plus a REST backfill on every (re)connect so a dropped connection
never loses a story. Uses the ALPACA_API_KEY / ALPACA_SECRET_KEY the app
already has; no new subscription.

Every story is:
  * stored once (Alpaca's id), updated in place when Benzinga revises it;
  * marked recycled when the same ticker had a near-identical headline in the
    last 7 days, and commentary when it is a mover list or "why is X moving";
  * classified and scored 0-100 by transparent rules (category, size of the
    deal against the company, freshness, float) — catalyst STRENGTH, never a
    probability that the stock goes up;
  * stamped with the price and volume when Tradestaar detected it, so the
    page can show the move since the news.

An optional AI review (RADAR_AI_ENABLED=1, uses ANTHROPIC_API_KEY) runs in
the background after the alert, capped per hour; it never delays a story.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

logger = logging.getLogger(__name__)

STREAM_URL = "wss://stream.data.alpaca.markets/v1beta1/news"
REST_URL = "https://data.alpaca.markets/v1beta1/news"
KEEP_DAYS = 7
RECYCLE_DAYS = 7
RECYCLE_SIMILARITY = 0.8
BACKFILL_LIMIT = 50
RECONNECT_MAX = 60
STATUS_FILE = "news_status.json"

AI_MAX_PER_HOUR = int(os.environ.get("RADAR_AI_MAX_PER_HOUR", "20") or 20)
AI_MIN_SCORE = 40


def configured() -> bool:
    from news_fetcher import _alpaca_keys
    key, secret = _alpaca_keys()
    return bool(key and secret)


def ai_enabled() -> bool:
    return os.environ.get("RADAR_AI_ENABLED", "").strip().lower() in ("1", "true", "yes") and bool(
        os.environ.get("ANTHROPIC_API_KEY"))


# ── classification ──────────────────────────────────────────────────────────

# (key, label, direction, base points, pattern). First match wins, so the
# specific negatives come before the broad positives.
CATEGORIES = [
    ("fda_negative", "FDA setback", "bearish", 35,
     r"\b(complete response letter|crl\b|clinical hold|refuse to file|fda (reject\w*|declin\w*)|not approv\w*)"),
    ("trial_negative", "Trial failure", "bearish", 32,
     r"\b(fail(s|ed)? to meet|did not meet|missed (its |the )?primary endpoint|discontinu\w* (the )?(trial|study|program))"),
    ("offering", "Share offering / dilution", "bearish", 30,
     r"\b(public offering|registered direct|private placement|at[- ]the[- ]market|\batm\b (offering|program|facility)|"
     r"priced? (an? )?(\$[\d.,]+ ?\w* )?offering|offering of (common|ordinary)|warrants? (exercise|inducement)|"
     r"convertible (notes?|debentures?|preferred)|equity line|purchase agreement with lincoln|shelf registration)\b"),
    ("reverse_split", "Reverse split", "bearish", 25, r"\breverse (stock )?split\b"),
    ("going_concern", "Going-concern / delisting risk", "bearish", 30,
     r"\b(going concern|delisting|deficiency (letter|notice)|non-?compliance|minimum bid price|chapter 11|bankrupt\w*)\b"),
    ("fda_approval", "FDA approval / designation", "bullish", 38,
     r"\b(fda (approv\w*|clear\w*|grant\w*|accept\w*)|(receives?|granted|wins?) .{0,30}(fda|ema) (approval|clearance)|"
     r"510\(k\)|breakthrough (therapy|device) designation|fast track designation|orphan drug designation|"
     r"(bla|nda|pma) (approv\w*|accept\w*))"),
    ("trial_positive", "Positive clinical data", "bullish", 32,
     r"\b(met (its |the )?primary endpoint|positive (topline|top-line|interim|phase|clinical|data|results)|"
     r"statistically significant|achieved (its |the )?primary)"),
    ("acquisition_target", "Being acquired", "bullish", 40,
     r"\b(to be acquired|agrees? to be acquired|definitive (merger )?agreement to be acquired|"
     r"(will be|being) acquired|tender offer for|take(s)? private|go(es|ing)? private|buyout (offer|proposal))\b"),
    ("acquisition", "Merger / acquisition", "uncertain", 22,
     r"\b(merger|acquisition|acquires?|to acquire|definitive agreement|business combination)\b"),
    ("gov_contract", "Government contract", "bullish", 28,
     r"\b(department of (defense|energy|homeland|war)|\bdod\b|u\.?s\.? (army|navy|air force|space force|government)|"
     r"darpa|barda|nasa|\bnih\b|federal (contract|award)|government contract|task order|\bidiq\b|"
     r"(army|navy|air force|marine corps) (contract|award|order))"),
    ("revenue_agreement", "Revenue agreement / order", "bullish", 22,
     r"\b(purchase order|supply agreement|(multi|multiple)-year (contract|agreement)|master services agreement|"
     r"(wins?|awarded|secures?|lands?|receives?) .{0,40}(contract|order|award)|order (worth|valued)|"
     r"commercial agreement|distribution agreement|offtake)\b"),
    ("strategic_investment", "Strategic investment", "bullish", 22,
     r"\b(strategic investment|(invests?|investment of) \$[\d.,]+ ?(million|billion|m|b)\b .{0,30}\bin\b|"
     r"equity investment (from|by))"),
    ("partnership", "Partnership / collaboration", "bullish", 18,
     r"\b(partnership|partners with|collaborat\w*|strategic alliance|joint venture|licens(e|ing) agreement|"
     r"memorandum of understanding|\bmou\b|teams? up with)\b"),
    ("institutional", "Institutional stake", "bullish", 15,
     r"\b(13d|13g|stake in|takes? (a )?\d+(\.\d+)?% stake|activist|increases? (its )?stake)\b"),
    ("earnings_beat", "Earnings beat / raise", "bullish", 22,
     r"\b(beats?|tops?|exceeds?|surpass\w*) .{0,25}(estimates?|expectations|consensus)|raises? .{0,20}(guidance|outlook)|"
     r"record (quarterly |annual )?(revenue|sales)\b"),
    ("earnings_miss", "Earnings miss / cut", "bearish", 22,
     r"\b(miss(es|ed)?|falls? short of|below) .{0,25}(estimates?|expectations|consensus)|"
     r"(cuts?|lowers?|withdraws?) .{0,20}(guidance|outlook)"),
    ("earnings", "Earnings report", "uncertain", 12,
     r"\b(q[1-4] (results|earnings)|(first|second|third|fourth)[- ]quarter (results|earnings)|reports? .{0,20}results)\b"),
    ("patent", "Patent", "bullish", 12, r"\b(patent (grant\w*|issu\w*|allow\w*|award\w*)|notice of allowance|granted .{0,20}patent)\b"),
    ("product", "Product announcement", "bullish", 10, r"\b(launch(es|ed)?|unveil\w*|introduc\w*|debuts?|rolls? out|commercial availability)\b"),
    ("analyst", "Analyst action", "uncertain", 8, r"\b(upgrade\w*|downgrade\w*|price target|initiates? coverage|reiterat\w*)\b"),
]
_CATS = [(k, label, d, pts, re.compile(p, re.I)) for k, label, d, pts, p in CATEGORIES]

_COMMENTARY = re.compile(
    r"\b(why .{0,40} (is|are) (moving|trading|soaring|falling|up|down|higher|lower|surging|plunging)|"
    r"shares (are )?(trading|moving) (higher|lower)|stocks? moving in|what's going on with|"
    r"here's why|recap|week in review|market clubhouse|earnings preview|options activity|"
    r"(top|biggest) (gainers|losers|movers))\b", re.I)

_MONEY = re.compile(r"\$\s?([\d,]+(?:\.\d+)?)\s*(billion|million|thousand|bn|mm|m|b|k)?\b", re.I)
_MULT = {"billion": 1e9, "bn": 1e9, "b": 1e9, "million": 1e6, "mm": 1e6, "m": 1e6, "thousand": 1e3, "k": 1e3}


def dollar_amounts(text: str) -> list[float]:
    out = []
    for num, unit in _MONEY.findall(text or ""):
        try:
            v = float(num.replace(",", ""))
        except ValueError:
            continue
        v *= _MULT.get((unit or "").lower(), 1)
        if v >= 100_000:          # "$5" in a headline is a share price, not a deal size
            out.append(v)
    return out


def classify(headline: str, summary: str = "") -> dict:
    text = f"{headline or ''}. {summary or ''}"
    for key, label, direction, pts, rx in _CATS:
        m = rx.search(text)
        if m:
            where = "headline" if rx.search(headline or "") else "summary"
            return {"category": key, "label": label, "direction": direction, "base": pts,
                    "evidence": m.group(0)[:120], "matched_in": where}
    return {"category": "other", "label": "Other news", "direction": "neutral", "base": 5, "evidence": "",
            "matched_in": None}


def score(story: dict, *, now: datetime, market_cap: float | None = None, revenue: float | None = None,
          float_shares: float | None = None) -> dict:
    """Catalyst strength 0-100 from named, visible parts. Not a probability."""
    c = classify(story.get("headline") or "", story.get("summary") or "")
    parts = [{"name": f"Category: {c['label']}", "points": c["base"],
              "why": (f"matched \"{c['evidence']}\" in the {c['matched_in']}" if c["evidence"] else "no catalyst pattern matched")}]
    amounts = dollar_amounts(f"{story.get('headline') or ''} {story.get('summary') or ''}")
    deal = max(amounts) if amounts else None
    sig = None
    if deal and (revenue or market_cap):
        base_name, base = ("annual revenue", revenue) if revenue else ("market value", market_cap)
        sig = deal / base
        pts = 30 if sig >= .5 else 22 if sig >= .2 else 12 if sig >= .05 else 4
        parts.append({"name": "Size vs. company", "points": pts,
                      "why": f"${deal:,.0f} is {sig:.0%} of {base_name} (${base:,.0f})"})
    elif deal:
        parts.append({"name": "Size vs. company", "points": 0,
                      "why": f"${deal:,.0f} mentioned; company size unknown, so not scored"})
    else:
        parts.append({"name": "Size vs. company", "points": 0, "why": "no dollar value in the story"})
    pub = _parse(story.get("published_at"))
    age = (now - pub).total_seconds() if pub else None
    fp = 15 if age is not None and age <= 300 else 10 if age is not None and age <= 1800 else \
        6 if age is not None and age <= 7200 else 2 if age is not None and age <= 86400 else 0
    parts.append({"name": "Freshness", "points": fp,
                  "why": "publication time unknown" if age is None else f"published {_age_words(age)} ago"})
    if float_shares:
        flp = 10 if float_shares < 20e6 else 5 if float_shares < 50e6 else 0
        parts.append({"name": "Float", "points": flp, "why": f"float {float_shares / 1e6:.1f}M shares"})
    else:
        parts.append({"name": "Float", "points": 0, "why": "float unknown, not scored"})
    total = sum(p["points"] for p in parts)
    flags = []
    if story.get("recycled_of"):
        total = min(total, 20)
        flags.append("recycled")
    if story.get("commentary"):
        total = min(total, 15)
        flags.append("commentary")
    total = max(0, min(100, int(round(total))))
    conf = ("high" if c["category"] != "other" and c["matched_in"] == "headline" and (sig is not None or c["base"] >= 30)
            else "medium" if c["category"] != "other" else "low")
    dilution = ("confirmed" if c["category"] == "offering" and re.search(r"\b(priced|closes?|closing of|completed)\b",
                                                                           story.get("headline") or "", re.I)
                else "potential" if c["category"] in ("offering", "reverse_split") else
                "unknown")
    return {"score": total, "category": c["category"], "label": c["label"], "direction": c["direction"],
            "parts": parts, "confidence": conf, "deal_value": deal, "significance": sig,
            "dilution": dilution, "flags": flags,
            "note": "Catalyst strength from the rules shown — not a probability that the price rises."}


def _age_words(sec: float) -> str:
    sec = max(0, int(sec))
    return f"{sec}s" if sec < 60 else f"{sec // 60}m" if sec < 3600 else f"{sec // 3600}h"


def _parse(ts) -> datetime | None:
    if not ts:
        return None
    try:
        d = datetime.fromisoformat(str(ts).replace("Z", "+00:00"))
        return d if d.tzinfo else d.replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        return None


_WORD = re.compile(r"[a-z]+")
_FILL = {"the", "a", "an", "of", "to", "in", "on", "for", "and", "with", "its", "inc", "corp", "ltd", "announces",
         "announced", "reports", "shares", "stock", "company"}


def words(text: str) -> set[str]:
    return {w for w in _WORD.findall((text or "").lower()) if len(w) > 2 and w not in _FILL}


def fingerprint(headline: str) -> str:
    return hashlib.sha1(" ".join(sorted(words(headline))).encode()).hexdigest()[:16]


def similar(a: str, b: str) -> float:
    wa, wb = words(a), words(b)
    if not wa or not wb:
        return 0.0
    return len(wa & wb) / len(wa | wb)


# ── storage ─────────────────────────────────────────────────────────────────

def _create_tables(conn) -> None:
    conn.execute("""
        CREATE TABLE IF NOT EXISTS radar_news (
            id TEXT PRIMARY KEY,
            headline TEXT NOT NULL,
            summary TEXT,
            source TEXT,
            author TEXT,
            url TEXT,
            symbols TEXT NOT NULL,
            published_at TEXT,
            updated_at TEXT,
            detected_at TEXT NOT NULL,
            fingerprint TEXT,
            recycled_of TEXT,
            commentary INTEGER DEFAULT 0,
            analysis TEXT,
            prices TEXT,
            ai TEXT
        )
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS radar_news_detected ON radar_news (detected_at)")


def ensure_tables(conn) -> None:
    from database import ensure_schema
    ensure_schema(conn, "radar_news", ["radar_news", "radar_news_detected"], _create_tables)


def _db(conn=None):
    if conn is not None:
        return conn, False
    from database import get_db
    return get_db(), True


def _row(r) -> dict:
    keys = ("id", "headline", "summary", "source", "author", "url", "symbols", "published_at", "updated_at",
            "detected_at", "fingerprint", "recycled_of", "commentary", "analysis", "prices", "ai")
    d = dict(zip(keys, r))
    for k in ("symbols", "analysis", "prices", "ai"):
        try:
            d[k] = json.loads(d[k]) if d[k] else ({} if k != "symbols" else [])
        except (TypeError, ValueError):
            d[k] = {} if k != "symbols" else []
    d["commentary"] = bool(d["commentary"])
    return d


_COLS = ("id, headline, summary, source, author, url, symbols, published_at, updated_at, detected_at, "
         "fingerprint, recycled_of, commentary, analysis, prices, ai")


def normalize(msg: dict) -> dict | None:
    """An Alpaca news message (stream or REST) → a story dict, or None."""
    headline = str(msg.get("headline") or "").strip()
    sid = msg.get("id")
    if not headline or sid is None:
        return None
    syms = sorted({str(s).upper() for s in msg.get("symbols") or [] if re.fullmatch(r"[A-Za-z.]{1,6}", str(s))})
    return {"id": str(sid), "headline": headline[:400], "summary": str(msg.get("summary") or "")[:1200],
            "source": str(msg.get("source") or "benzinga"), "author": str(msg.get("author") or "")[:80],
            "url": str(msg.get("url") or ""), "symbols": syms,
            "published_at": msg.get("created_at") or msg.get("updated_at"),
            "updated_at": msg.get("updated_at")}


def recent(hours: float = 24, conn=None, *, symbol: str | None = None, limit: int = 200) -> list[dict]:
    conn, owns = _db(conn)
    try:
        ensure_tables(conn)
        since = (datetime.now(timezone.utc) - timedelta(hours=hours)).isoformat()
        rows = conn.execute(f"SELECT {_COLS} FROM radar_news WHERE detected_at >= ? ORDER BY detected_at DESC LIMIT ?",
                            (since, int(limit) * (5 if symbol else 1))).fetchall()
        out = [_row(r) for r in rows]
        if symbol:
            out = [s for s in out if symbol in s["symbols"]][:limit]
        return out
    finally:
        if owns:
            conn.close()


def get(sid: str, conn=None) -> dict | None:
    conn, owns = _db(conn)
    try:
        ensure_tables(conn)
        r = conn.execute(f"SELECT {_COLS} FROM radar_news WHERE id=?", (str(sid),)).fetchone()
        return _row(r) if r else None
    finally:
        if owns:
            conn.close()


def _recycled(conn, story: dict, now: datetime) -> str | None:
    """Id of an earlier story on the same ticker with a near-identical headline."""
    if not story["symbols"]:
        return None
    since = (now - timedelta(days=RECYCLE_DAYS)).isoformat()
    rows = conn.execute("SELECT id, headline, symbols, fingerprint FROM radar_news WHERE detected_at >= ? AND id <> ?",
                        (since, story["id"])).fetchall()
    fp = fingerprint(story["headline"])
    for rid, head, syms, rfp in rows:
        try:
            other = set(json.loads(syms or "[]"))
        except ValueError:
            continue
        if not other & set(story["symbols"]):
            continue
        if rfp == fp or similar(head, story["headline"]) >= RECYCLE_SIMILARITY:
            return rid
    return None


def ingest(msg: dict, *, now: datetime | None = None, conn=None, context=None) -> tuple[dict | None, bool]:
    """Store one story. Returns (story, is_new). A revision of a known id updates
    it in place and is not new. `context(symbols)` -> {sym: {price, volume, gain_pct,
    float, market_cap, revenue}} supplies the detection snapshot."""
    story = normalize(msg)
    if not story:
        return None, False
    now = now or datetime.now(timezone.utc)
    conn, owns = _db(conn)
    try:
        ensure_tables(conn)
        old = conn.execute("SELECT detected_at, prices FROM radar_news WHERE id=?", (story["id"],)).fetchone()
        story["fingerprint"] = fingerprint(story["headline"])
        story["commentary"] = bool(_COMMENTARY.search(story["headline"])) or _is_roundup(story)
        story["recycled_of"] = _recycled(conn, story, now)
        ctx = {}
        if context and story["symbols"]:
            try:
                ctx = context(story["symbols"]) or {}
            except Exception as exc:
                logger.debug("news context: %s", exc)
        lead = story["symbols"][0] if story["symbols"] else None
        lc = ctx.get(lead) or {}
        analysis = score(story, now=now, market_cap=lc.get("market_cap"), revenue=lc.get("revenue"),
                         float_shares=lc.get("float"))
        if old:
            prices = json.loads(old[1] or "{}")
            detected = old[0]
        else:
            detected = now.isoformat()
            pub = _parse(story["published_at"])
            lag = (now - pub).total_seconds() if pub else None
            prices = {s: {"price": (ctx.get(s) or {}).get("price"), "volume": (ctx.get(s) or {}).get("volume"),
                          "gain_pct": (ctx.get(s) or {}).get("gain_pct"), "at": detected,
                          # The detection price stands in for the publication price only when
                          # Tradestaar saw the story within two minutes of publication.
                          "at_publication": lag is not None and lag <= 120}
                      for s in story["symbols"]}
            prices["_latency_s"] = round(lag, 1) if lag is not None else None
        vals = (story["headline"], story["summary"], story["source"], story["author"], story["url"],
                json.dumps(story["symbols"]), story["published_at"], story["updated_at"], detected,
                story["fingerprint"], story["recycled_of"], int(story["commentary"]), json.dumps(analysis),
                json.dumps(prices))
        if old:
            conn.execute("UPDATE radar_news SET headline=?, summary=?, source=?, author=?, url=?, symbols=?, "
                         "published_at=?, updated_at=?, detected_at=?, fingerprint=?, recycled_of=?, commentary=?, "
                         "analysis=?, prices=? WHERE id=?", vals + (story["id"],))
        else:
            conn.execute(f"INSERT INTO radar_news ({_COLS}) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                         (story["id"],) + vals + ("{}",))
        conn.commit()
        story.update(detected_at=detected, analysis=analysis, prices=prices, ai={})
        return story, not old
    finally:
        if owns:
            conn.close()


def _is_roundup(story: dict) -> bool:
    import radar
    return radar.is_roundup({"headline": story["headline"], "tickers": story["symbols"]})


def prune(conn=None, days: int = KEEP_DAYS) -> None:
    conn, owns = _db(conn)
    try:
        ensure_tables(conn)
        conn.execute("DELETE FROM radar_news WHERE detected_at < ?",
                     ((datetime.now(timezone.utc) - timedelta(days=days)).isoformat(),))
        conn.commit()
    finally:
        if owns:
            conn.close()


def index(hours: float = 72, conn=None) -> dict[str, dict]:
    """{symbol: newest genuine catalyst} for every ticker with a story in `hours`.
    One query per scan pass instead of one network lookup per stock."""
    out: dict[str, dict] = {}
    for s in recent(hours, conn, limit=5000):          # newest first
        if s["recycled_of"] or s["commentary"]:
            continue
        a = s.get("analysis") or {}
        for sym in s["symbols"]:
            if sym not in out:
                out[sym] = {"headline": s["headline"][:200], "source": (s["source"] or "").title(), "url": s["url"],
                            "published_at": s["published_at"] or s["detected_at"], "story_id": s["id"],
                            "score": a.get("score"), "direction": a.get("direction"), "label": a.get("label")}
    return out


def catalyst_for(sym: str, hours: float, conn=None) -> dict | None:
    """Newest genuine (not recycled, not commentary) story tagged to `sym`."""
    for s in recent(hours, conn, symbol=sym, limit=20):
        if s["recycled_of"] or s["commentary"]:
            continue
        a = s.get("analysis") or {}
        return {"headline": s["headline"][:200], "source": s["source"].title(), "url": s["url"],
                "published_at": s["published_at"] or s["detected_at"], "story_id": s["id"],
                "score": a.get("score"), "direction": a.get("direction"), "label": a.get("label")}
    return None


# ── status (shared through a file: the stream runs in the leader process) ───

def _status_path() -> Path:
    import radar
    return radar.DIR / STATUS_FILE


def write_status(**kw) -> None:
    import radar
    path = _status_path()
    cur = radar._read(path) or {}
    cur.update(kw)
    try:
        radar._write(path, cur)
    except OSError as exc:
        logger.debug("news status: %s", exc)


def status() -> dict:
    import radar
    st = radar._read(_status_path()) or {}
    st["configured"] = configured()
    return st


# ── the stream ──────────────────────────────────────────────────────────────

def _context(symbols: list[str]) -> dict:
    """Detection snapshot from the Radar board (price, volume, float)."""
    import radar
    import radar_data
    snap = radar.snapshot()
    rows = radar.recent_news_rows(snap, time.time())
    out = {}
    missing = []
    for s in symbols:
        r = rows.get(s)
        if r:
            fl = r.get("float_info") or radar_data.cached_float(s) or {}
            out[s] = {"price": r.get("price"), "volume": r.get("volume"), "gain_pct": r.get("gain_pct"),
                      "float": fl.get("float") or fl.get("outstanding"),
                      "market_cap": (r.get("price") or 0) * fl["outstanding"] if fl.get("outstanding") and r.get("price") else None}
        else:
            missing.append(s)
    if missing:
        try:
            import schwab
            got = schwab.fetch_quotes(missing[:20], fields="quote") or {}
            for s, entry in got.items():
                q = schwab.parse_quote_entry(entry) or {}
                if q.get("price") and 0 <= time.time() - q["epoch"] <= radar.RECENT_TRADE_SECONDS:
                    out[s] = {"price": q["price"], "volume": q.get("day_volume"), "gain_pct": q.get("change_pct")}
        except Exception as exc:
            logger.debug("news quotes: %s", exc)
    return out


def backfill(fetch=None, *, now=None, conn=None, on_new=None) -> int:
    """Latest stories over REST: fills any gap while the stream was down."""
    if fetch is None:
        def fetch():
            import urllib.parse
            import urllib.request
            from news_fetcher import _alpaca_keys
            key, secret = _alpaca_keys()
            params = {"limit": BACKFILL_LIMIT, "sort": "desc", "include_content": "false"}
            req = urllib.request.Request(REST_URL + "?" + urllib.parse.urlencode(params),
                                         headers={"APCA-API-KEY-ID": key, "APCA-API-SECRET-KEY": secret})
            with urllib.request.urlopen(req, timeout=8) as resp:
                return (json.loads(resp.read().decode()) or {}).get("news") or []
    n = 0
    for msg in reversed(fetch() or []):
        story, new = ingest(msg, now=now, conn=conn, context=_context if conn is None else None)
        if new:
            n += 1
            if on_new:
                on_new(story)
    return n


class Stream:
    """One WebSocket connection with automatic reconnect and REST backfill."""

    def __init__(self, *, connect=None, on_new=None, backfill_fn=None, clock=time.time):
        self.connect_fn = connect or self._connect
        self.on_new = on_new
        self.backfill_fn = backfill_fn or (lambda: backfill(on_new=self.on_new))
        self.clock = clock
        self.ws = None
        self.delay = 1

    def _connect(self):
        import simple_websocket
        from news_fetcher import _alpaca_keys
        key, secret = _alpaca_keys()
        ws = simple_websocket.Client.connect(STREAM_URL)
        ws.send(json.dumps({"action": "auth", "key": key, "secret": secret}))
        deadline = time.time() + 10
        authed = False
        while time.time() < deadline and not authed:
            raw = ws.receive(timeout=3)
            for m in json.loads(raw) if raw else []:
                if m.get("T") == "error":
                    raise RuntimeError(f"Alpaca news stream: {m.get('msg')} ({m.get('code')})")
                if m.get("T") == "success" and m.get("msg") == "authenticated":
                    authed = True
        if not authed:
            raise TimeoutError("Alpaca news stream did not authenticate")
        ws.send(json.dumps({"action": "subscribe", "news": ["*"]}))
        return ws

    def handle(self, raw: str) -> int:
        n = 0
        try:
            msgs = json.loads(raw)
        except ValueError:
            return 0
        for m in msgs if isinstance(msgs, list) else [msgs]:
            if m.get("T") == "n":
                story, new = ingest(m, context=_context)
                write_status(last_message_at=self.clock())
                if new:
                    n += 1
                    if self.on_new:
                        try:
                            self.on_new(story)
                        except Exception as exc:
                            logger.debug("news on_new: %s", exc)
            elif m.get("T") == "error":
                write_status(last_error_at=self.clock(), error=f"{m.get('msg')} ({m.get('code')})")
        return n

    def run_once(self) -> None:
        """Connect, backfill, then read until the connection drops."""
        try:
            self.ws = self.connect_fn()
            write_status(connected=True, connected_at=self.clock(), last_ok=self.clock(), error=None)
            self.delay = 1
            try:
                self.backfill_fn()
            except Exception as exc:
                logger.info("news backfill: %s", exc)
            while True:
                raw = self.ws.receive(timeout=30)
                if raw is None:
                    write_status(last_ok=self.clock())       # idle but connected
                    continue
                self.handle(raw)
                write_status(last_ok=self.clock())
        except Exception as exc:
            write_status(connected=False, last_error_at=self.clock(), error=f"{type(exc).__name__}: {exc}"[:200])
            logger.info("news stream dropped: %s", exc)
        finally:
            try:
                if self.ws:
                    self.ws.close()
            except Exception:
                pass
            self.ws = None

    def forever(self) -> None:
        while True:
            self.run_once()
            time.sleep(self.delay)
            self.delay = min(RECONNECT_MAX, self.delay * 2)


_thread: threading.Thread | None = None
_lock = threading.Lock()


def start_background(on_new=None) -> None:
    global _thread
    if not configured():
        write_status(connected=False, error="ALPACA_API_KEY / ALPACA_SECRET_KEY not set")
        return
    with _lock:
        if _thread and _thread.is_alive():
            return
        _thread = threading.Thread(target=Stream(on_new=on_new).forever, daemon=True, name="radar-news-stream")
        _thread.start()


# ── optional AI review (asynchronous, capped) ───────────────────────────────

_ai_times: list[float] = []
_ai_lock = threading.Lock()

AI_PROMPT = """You review one financial news story for a small-cap stock scanner.
Answer ONLY with JSON: {"category": str, "direction": "bullish"|"bearish"|"neutral"|"uncertain",
"why_it_matters": str (<= 2 sentences), "genuinely_new": true|false|null, "dilution_risk": "none"|"potential"|"confirmed"|"unknown",
"evidence": [short quotes from the story], "confidence": "low"|"medium"|"high"}.
Use only the text given. If something is not in the text, say unknown; never invent numbers.
Do not predict the stock price or give a probability of a price move."""


def ai_review(story: dict, *, client=None) -> dict | None:
    if not ai_enabled() and client is None:
        return None
    with _ai_lock:
        cutoff = time.time() - 3600
        while _ai_times and _ai_times[0] < cutoff:
            _ai_times.pop(0)
        if len(_ai_times) >= AI_MAX_PER_HOUR:
            return None
        _ai_times.append(time.time())
    try:
        if client is None:
            import anthropic
            client = anthropic.Anthropic(api_key=os.environ.get("ANTHROPIC_API_KEY", ""), timeout=30.0, max_retries=0)
        model = os.environ.get("RADAR_AI_MODEL") or os.environ.get("ANTHROPIC_NEWS_MODEL", "claude-sonnet-4-6")
        text = (f"Ticker(s): {', '.join(story.get('symbols') or [])}\nHeadline: {story.get('headline')}\n"
                f"Summary: {story.get('summary') or '(none)'}\nPublished: {story.get('published_at')}")
        resp = client.messages.create(model=model, max_tokens=500, system=AI_PROMPT,
                                      messages=[{"role": "user", "content": text}])
        raw = "".join(getattr(b, "text", "") for b in resp.content).strip()
        m = re.search(r"\{.*\}", raw, re.S)
        out = json.loads(m.group(0)) if m else None
    except Exception as exc:
        logger.info("radar AI review: %s", exc)
        return None
    if not isinstance(out, dict):
        return None
    out = {k: out.get(k) for k in ("category", "direction", "why_it_matters", "genuinely_new", "dilution_risk",
                                   "evidence", "confidence")}
    out["model"] = "AI review (text of the story only)"
    out["at"] = datetime.now(timezone.utc).isoformat()
    return out


def save_ai(sid: str, review: dict, conn=None) -> None:
    conn, owns = _db(conn)
    try:
        ensure_tables(conn)
        conn.execute("UPDATE radar_news SET ai=? WHERE id=?", (json.dumps(review), str(sid)))
        conn.commit()
    finally:
        if owns:
            conn.close()


def review_later(story: dict) -> None:
    """Queue an AI review without holding up the alert."""
    if not ai_enabled() or (story.get("analysis") or {}).get("score", 0) < AI_MIN_SCORE:
        return

    def run():
        r = ai_review(story)
        if r:
            save_ai(story["id"], r)
    threading.Thread(target=run, name="radar-ai", daemon=True).start()


# ── views ───────────────────────────────────────────────────────────────────

def feed_item(s: dict, rows: dict, now: datetime) -> dict:
    """A stored story with the board's current price, move since detection,
    relative volume, float and spread for its lead ticker."""
    a = s.get("analysis") or {}
    lead = (s.get("symbols") or [None])[0]
    r = rows.get(lead) or {}
    p0 = ((s.get("prices") or {}).get(lead) or {})
    since = None
    if p0.get("price") and r.get("price"):
        since = round((r["price"] / p0["price"] - 1) * 100, 2)
    vol_since = None
    if p0.get("volume") is not None and r.get("volume") is not None:
        vol_since = max(0, int(r["volume"]) - int(p0["volume"] or 0))
    pub = _parse(s.get("published_at"))
    det = _parse(s.get("detected_at"))
    fl = r.get("float_info") or {}
    return {
        "id": s["id"], "headline": s["headline"], "summary": s.get("summary") or "", "url": s.get("url"),
        "source": (s.get("source") or "").title(), "symbols": s.get("symbols") or [], "lead": lead,
        "name": r.get("name") or "", "published_at": s.get("published_at"), "detected_at": s.get("detected_at"),
        "age_s": int((now - pub).total_seconds()) if pub else None,
        "latency_s": (s.get("prices") or {}).get("_latency_s"),
        "price": r.get("price"), "gain_pct": r.get("gain_pct"), "rvol": r.get("rvol"),
        "float": fl.get("float"), "outstanding": fl.get("outstanding"),
        "spread_pct": r.get("spread_pct"), "spread_state": r.get("spread_state"),
        "price_at_detect": p0.get("price"), "price_is_publication": bool(p0.get("at_publication")),
        "move_since_pct": since, "volume_since": vol_since,
        "score": a.get("score"), "label": a.get("label"), "direction": a.get("direction"), "category": a.get("category"),
        "confidence": a.get("confidence"), "parts": a.get("parts") or [], "dilution": a.get("dilution"),
        "deal_value": a.get("deal_value"), "significance": a.get("significance"), "flags": a.get("flags") or [],
        "recycled": bool(s.get("recycled_of")), "commentary": bool(s.get("commentary")),
        "ai": s.get("ai") or {}, "detected": det.isoformat() if det else None,
    }


def before_the_move(items: list[dict], crit: dict) -> list[dict]:
    """Fresh, significant, not-yet-moved stories on stocks in the price range."""
    out = []
    for it in items:
        if it["recycled"] or it["commentary"] or (it["score"] or 0) < 40:
            continue
        if it["direction"] not in ("bullish", "uncertain"):
            continue
        if it["age_s"] is None or it["age_s"] > 3 * 3600:
            continue
        p = it["price"]
        if p is None or not crit["price_min"] <= p <= crit["price_max"]:
            continue
        # Daily gain cannot establish the move since detection.
        moved = it["move_since_pct"]
        if moved is None or abs(moved) >= 2.0:
            continue
        out.append(it)
    out.sort(key=lambda x: (-(x["score"] or 0), x["age_s"] or 0))
    return out
