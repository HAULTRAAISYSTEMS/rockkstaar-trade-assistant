"""Tradestaar Radar — small-cap momentum scanner (R1: the free Schwab path).

Radar is a day-trading division kept apart from the long-term investing side:
its own tables (radar_*), its own alert kind ("radar"), its own pages. It
shows, scores and alerts; it never places or automates an order.

Data path in R1 (no paid feed):

    universe   every listed common stock, from Nasdaq Trader's free symbol
               directory (nasdaqlisted.txt + otherlisted.txt), refreshed daily
    full pass  Schwab batch quotes for the whole universe, 200 symbols a
               call, every FULL_EVERY seconds (~28 calls a pass)
    hot pass   the stocks already moving, re-quoted every HOT_EVERY seconds
    catalyst   ticker-tagged news (Benzinga via Alpaca, Finnhub, ...) for the
               stocks that pass price, gain and volume
    halts      Nasdaq Trader's free trade-halt RSS, polled once a minute
               (their stated limit), plus Schwab's own security status

One worker (the background leader) runs the loop and writes a snapshot file;
every worker serves /api/radar/scan from that file, scoring it against the
viewer's own criteria. Nothing here invents a number: a pillar with no data
(float, until a float source is connected) is shown as "no data" and is
left out of the score rather than guessed.

The Five Pillars (defaults, each customizable per user):
    1 price      $2 to $20
    2 gain       +10% or more on the day (vs. yesterday's close, any session)
    3 rel. vol   5x or more — today's volume against the 10-day average daily
                 volume, paced to the share of the regular session elapsed
    4 float      under 20M shares        (no data in R1)
    5 catalyst   a ticker-tagged headline in the last 24 hours
"""
from __future__ import annotations

import fcntl
import json
import logging
import math
import os
import re
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

logger = logging.getLogger(__name__)

ET = ZoneInfo("America/New_York")
DIR = Path(os.environ.get("RADAR_DIR", "/tmp/radar"))
SNAPSHOT = "scan.json"
MODE = "free"                       # "free" = Schwab polling; a paid stream later
SOURCE_LABEL = "Schwab quotes (polled)"
STREAM_LABEL = "Schwab live stream + polled scan"
STREAM_MAX = 150                    # movers streamed tick-by-tick (shared Schwab connection)
STREAM_FRESH = 5                    # seconds: older streamed quotes are ignored

# "Running now": a move caught while it happens, before the day's gain gets big.
RUN = {
    "window": 120,          # look back this many seconds
    "min_span": 45,         # need at least this much history to judge a move
    "spike_pct": 3.0,       # spike: up this much in the window …
    "spike_vol_x": 5.0,     # … on this multiple of a normal minute's volume
    "hod_pct": 1.5,         # new high of day: up this much in the window …
    "hod_vol_x": 3.0,       # … on this volume multiple
    "keep": 180,            # a running flag stays this long after the last hit
    "alert_every": 900,     # one alert per stock per kind per 15 minutes
    "max_spread": 3.0,      # wider spreads aren't tradable moves
    # Early momentum (detected at these floors; each user's settings narrow them).
    "fast60_pct": 1.0,      # up this much within ~60 seconds …
    "fast120_pct": 1.5,     # … or within ~2 minutes
    "fast_vol_x": 1.0,      # on at least normal volume for the window
    "surge_x": 4.0,         # last minute's volume rate vs. the minutes before …
    "surge_min_x": 3.0,     # … and vs. a normal minute
}
# One alert per stock per family per cooldown: a fast move that becomes a spike
# is one story, not two alerts.
RUN_FAMILY = {"fast_60": "move", "fast_120": "move", "spike": "move", "hod": "breakout", "pm_high": "breakout",
              "volume_surge": "volume", "halt_up": "halt", "resumed": "halt"}
RUN_KINDS = {"spike": "RUNNING", "fast_120": "FAST MOVE", "fast_60": "FAST MOVE", "hod": "NEW HIGH",
             "pm_high": "PREMARKET HIGH BREAK", "volume_surge": "VOLUME SURGE", "halt_up": "HALT UP",
             "resumed": "RESUMED"}
TRAIL_KEEP = 300            # seconds of price/volume history kept per symbol

FULL_EVERY = 90                     # seconds between whole-market passes
RECENT_TRADE_SECONDS = 120                # seconds since trade, regardless of cache age
HOT_EVERY = 10                      # seconds between passes over movers
HOT_MAX = 200                       # one Schwab call
BATCH = 200
QUOTE_FIELDS = "quote,fundamental,extended,regular"
HALTS_EVERY = 15                    # LULD pauses are an early "it's moving" signal
FULL_STEP = 6                       # whole-market batches per tick, so movers never wait a full pass
UNIVERSE_TTL = 20 * 3600
NEWS_TTL = 300
NEWS_PER_PASS = 40
NEWS_RETRY = 60                     # seconds before a failed news lookup is retried
ENRICH_PER_PASS = 8                 # float / volume-profile lookups per background round
ENRICH_TOP = 60                     # candidates kept enriched
SNAPSHOT_KEEP = 400                 # rows written for the API (loosest filter)

# Freshness for the free path. Green: the movers were re-quoted within 20 s
# and the whole market within 3 minutes. Red stops alerts.
FRESH = {"hot_green": 20, "hot_amber": 60, "full_green": 180, "full_amber": 420}

# The three scanners. The top-level criteria are the Five-Pillar scanner (the
# original Radar); Early Detection and Developing Momentum sit under "modes".
MODE_KEYS = ("early", "developing", "five")
MODE_LABELS = {"early": "Early Detection", "developing": "Developing Momentum", "five": "Five-Pillar Momentum"}
MODE_DEFAULTS = {
    "early": {"price_min": 2.0, "price_max": 20.0, "gain_min": 2.0, "rvol_min": 2.0,
              "float_max_m": 20.0, "news_hours": 24, "alerts": False},
    "developing": {"price_min": 2.0, "price_max": 20.0, "gain_min": 5.0, "rvol_min": 3.0,
                   "float_max_m": 20.0, "news_hours": 24, "alerts": False},
}
# Alert and early-momentum settings (per user).
ALERT_DEFAULTS = {"cooldown_min": 15, "news_alerts": True, "news_min_score": 60, "momentum_alerts": True,
                  "fast60_pct": 2.0, "fast120_pct": 3.0, "fast_vol_x": 1.5}
ALERT_LIMITS = {"cooldown_min": (1, 240), "news_min_score": (0, 100), "fast60_pct": (1.0, 50),
                "fast120_pct": (1.5, 50), "fast_vol_x": (1.0, 100)}
DEFAULTS = {"price_min": 2.0, "price_max": 20.0, "gain_min": 10.0, "rvol_min": 5.0,
            "float_max_m": 20.0, "news_hours": 24, "alerts": True,
            "modes": {k: dict(v) for k, v in MODE_DEFAULTS.items()}, **ALERT_DEFAULTS}
# Price tops out at $100: the snapshot keeps $0.50–$100 movers (Radar is a
# small-cap tool), so a wider setting would promise rows that never arrive.
LIMITS = {"price_min": (0.1, 100), "price_max": (0.1, 100), "gain_min": (0, 500),
          "rvol_min": (0, 100), "float_max_m": (0.1, 10000), "news_hours": (1, 168)}

PILLARS = ("price", "gain", "rvol", "float", "catalyst")
PILLAR_LABELS = {"price": "Price", "gain": "Gain", "rvol": "Rel. volume",
                 "float": "Float", "catalyst": "Catalyst"}

UNIVERSE_URLS = ("https://www.nasdaqtrader.com/dynamic/SymDir/nasdaqlisted.txt",
                 "https://www.nasdaqtrader.com/dynamic/SymDir/otherlisted.txt")
HALTS_URL = "https://www.nasdaqtrader.com/rss.aspx?feed=tradehalts"

_SYM = re.compile(r"^[A-Z]{1,5}$")
_NOT_COMMON = re.compile(r"\b(warrants?|units?|rights?|preferred|notes?|debentures?|depositary shares? representing"
                         r"|trust preferred|% |subordinated|when issued|acquisition corp)\b", re.I)

_lock = threading.Lock()
_thread: threading.Thread | None = None
_news_cache: dict[str, tuple[float, dict | None]] = {}


# ── settings ────────────────────────────────────────────────────────────────

def _flag(v) -> bool:
    return bool(v) and str(v).lower() not in ("0", "false", "off", "no")


def _clean_scanner(raw: dict | None, base: dict) -> dict:
    out = {k: base[k] for k in ("price_min", "price_max", "gain_min", "rvol_min", "float_max_m", "news_hours", "alerts")}
    for k, (lo, hi) in LIMITS.items():
        try:
            v = float((raw or {}).get(k))
        except (TypeError, ValueError):
            continue
        if lo <= v <= hi:
            out[k] = int(v) if k == "news_hours" else round(v, 2)
    if out["price_max"] < out["price_min"]:
        out["price_min"], out["price_max"] = out["price_max"], out["price_min"]
    if raw and "alerts" in raw:
        out["alerts"] = _flag(raw.get("alerts"))
    return out


def clean_criteria(raw: dict | None) -> dict:
    """Defaults overlaid with whatever valid numbers `raw` carries."""
    raw = raw or {}
    out = _clean_scanner(raw, DEFAULTS)
    modes = raw.get("modes") if isinstance(raw.get("modes"), dict) else {}
    out["modes"] = {k: _clean_scanner(modes.get(k), MODE_DEFAULTS[k]) for k in MODE_DEFAULTS}
    for k, default in ALERT_DEFAULTS.items():
        if isinstance(default, bool):
            out[k] = _flag(raw[k]) if k in raw else default
            continue
        lo, hi = ALERT_LIMITS[k]
        try:
            v = float(raw.get(k))
            out[k] = (int(v) if isinstance(default, int) else round(v, 2)) if lo <= v <= hi else default
        except (TypeError, ValueError):
            out[k] = default
    return out


def mode_criteria(crit: dict, mode: str) -> dict:
    """The flat criteria one scanner scores with."""
    if mode in MODE_DEFAULTS:
        return dict((crit.get("modes") or {}).get(mode) or MODE_DEFAULTS[mode])
    return {k: crit[k] for k in ("price_min", "price_max", "gain_min", "rvol_min", "float_max_m", "news_hours", "alerts")}


def update_criteria(current: dict, raw: dict) -> dict:
    """Merge a settings form into the stored criteria. `raw["mode"]` picks the scanner."""
    cur = clean_criteria(current)
    mode = raw.get("mode")
    if mode in MODE_DEFAULTS:
        merged = dict(cur["modes"][mode])
        if raw.get("reset"):
            merged = dict(MODE_DEFAULTS[mode])
        else:
            merged.update({k: v for k, v in raw.items() if k != "mode"})
        cur["modes"][mode] = merged
        return clean_criteria(cur)
    if raw.get("reset"):
        keep = {"modes": cur["modes"]}
        return clean_criteria(keep)
    cur.update({k: v for k, v in raw.items() if k != "mode"})
    return clean_criteria(cur)


def _create_tables(conn) -> None:
    conn.execute("""
        CREATE TABLE IF NOT EXISTS radar_settings (
            user_id INTEGER PRIMARY KEY,
            criteria TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )
    """)


def ensure_tables(conn) -> None:
    from database import ensure_schema
    ensure_schema(conn, "radar", ["radar_settings"], _create_tables)


def get_criteria(user_id: int, conn=None) -> dict:
    owns = conn is None
    if owns:
        from database import get_db
        conn = get_db()
    try:
        ensure_tables(conn)
        r = conn.execute("SELECT criteria FROM radar_settings WHERE user_id=?", (int(user_id),)).fetchone()
        try:
            return clean_criteria(json.loads(r[0]) if r else None)
        except (TypeError, ValueError):
            return clean_criteria(None)
    finally:
        if owns:
            conn.close()


def save_criteria(user_id: int, raw: dict, conn=None) -> dict:
    crit = clean_criteria(raw)
    owns = conn is None
    if owns:
        from database import get_db
        conn = get_db()
    try:
        ensure_tables(conn)
        now = datetime.now(timezone.utc).isoformat()
        conn.execute("INSERT INTO radar_settings (user_id, criteria, updated_at) VALUES (?,?,?) "
                     "ON CONFLICT (user_id) DO UPDATE SET criteria=excluded.criteria, updated_at=excluded.updated_at",
                     (int(user_id), json.dumps(crit), now))
        conn.commit()
        return crit
    finally:
        if owns:
            conn.close()


def alert_users(conn=None) -> dict[int, dict]:
    """{user_id: criteria} for everyone with Radar alerts on."""
    owns = conn is None
    if owns:
        from database import get_db
        conn = get_db()
    try:
        ensure_tables(conn)
        out = {}
        for uid, raw in conn.execute("SELECT user_id, criteria FROM radar_settings").fetchall():
            try:
                c = clean_criteria(json.loads(raw))
            except (TypeError, ValueError):
                continue
            # Radar alerts reach users with at least one scanner's alerts on; news and
            # momentum alerts then follow their own switches.
            if c["alerts"] or any(m["alerts"] for m in c["modes"].values()):
                out[int(uid)] = c
        return out
    finally:
        if owns:
            conn.close()


# ── universe ────────────────────────────────────────────────────────────────

def parse_symbol_directory(text: str, kind: str) -> list[dict]:
    """One Nasdaq Trader directory file → common stocks only.

    nasdaqlisted: Symbol|Security Name|Market Category|Test Issue|Financial Status|Round Lot|ETF|NextShares
    otherlisted:  ACT Symbol|Security Name|Exchange|CQS Symbol|ETF|Round Lot|Test Issue|NASDAQ Symbol
    """
    out = []
    lines = [ln for ln in (text or "").splitlines() if ln.strip()]
    if not lines:
        return out
    head = [h.strip() for h in lines[0].split("|")]
    idx = {h: i for i, h in enumerate(head)}
    sym_col = "Symbol" if kind == "nasdaq" else "ACT Symbol"
    if sym_col not in idx or "Security Name" not in idx:
        return out
    for ln in lines[1:]:
        if ln.startswith("File Creation Time"):
            continue
        f = ln.split("|")
        if len(f) < len(head):
            continue
        get = lambda col: f[idx[col]].strip() if col in idx else ""
        sym, name = get(sym_col).upper(), get("Security Name")
        if not _SYM.match(sym) or get("Test Issue") == "Y" or get("ETF") == "Y":
            continue
        if _NOT_COMMON.search(name):
            continue
        exch = "NASDAQ" if kind == "nasdaq" else {"A": "NYSE American", "N": "NYSE", "P": "NYSE Arca",
                                                   "Z": "Cboe BZX", "V": "IEX"}.get(get("Exchange"), get("Exchange"))
        out.append({"symbol": sym, "name": name[:80], "exchange": exch})
    return out


def _http_get(url: str, timeout: int = 15) -> str:
    import requests
    r = requests.get(url, timeout=timeout, headers={"User-Agent": "Tradestaar-Radar/1.0"})
    r.raise_for_status()
    return r.text


def load_universe(fetch=None) -> list[dict]:
    """Every listed common stock. Cached on disk for UNIVERSE_TTL; on a failed
    refresh the last good list is kept rather than scanning nothing."""
    fetch = fetch or _http_get
    path = DIR / "universe.json"
    cached = _read(path)
    if cached and time.time() - cached.get("at", 0) < UNIVERSE_TTL and cached.get("symbols"):
        return cached["symbols"]
    rows: list[dict] = []
    try:
        for url, kind in zip(UNIVERSE_URLS, ("nasdaq", "other")):
            rows.extend(parse_symbol_directory(fetch(url), kind))
    except Exception as exc:
        logger.warning("radar universe: %s", exc)
        rows = []
    seen, uniq = set(), []
    for r in rows:
        if r["symbol"] not in seen:
            seen.add(r["symbol"])
            uniq.append(r)
    if len(uniq) > 1000:
        _write(path, {"at": time.time(), "symbols": uniq})
        return uniq
    return (cached or {}).get("symbols") or []


# ── quotes → rows ───────────────────────────────────────────────────────────

def session_fraction(now: datetime) -> float | None:
    """Share of a typical session's volume done by `now` (see radar_data.curve_fraction):
    None in the premarket, 1.0 after the session and on days the market is closed."""
    import radar_data
    return radar_data.curve_fraction(now)


def row_from_quote(sym: str, entry: dict, now: datetime, meta: dict | None = None) -> dict | None:
    from schwab import parse_quote_entry
    q = parse_quote_entry(entry)
    if not q or not q.get("prev_close"):
        return None
    quote = (entry or {}).get("quote") or {}
    fund = (entry or {}).get("fundamental") or {}
    try:
        vol = float(quote.get("totalVolume") or 0)
    except (TypeError, ValueError):
        vol = 0.0
    try:
        avg10 = float(fund.get("avg10DaysVolume") or 0)
    except (TypeError, ValueError):
        avg10 = 0.0
    import radar_data
    rvol, basis = radar_data.relative_volume(vol, avg10, now, radar_data.cached_profile(sym, now))
    session = radar_data.session_of(now)["session"]
    bid, ask = q.get("bid"), q.get("ask")
    sp = radar_data.spread(bid, ask, session=session, quote_epoch=q.get("epoch"), now=now.timestamp())
    status = str(quote.get("securityStatus") or (entry or {}).get("securityStatus") or "").strip()
    meta = meta or {}
    fl = radar_data.cached_float(sym)
    return {
        "symbol": sym, "name": meta.get("name") or "", "exchange": meta.get("exchange") or "",
        "price": q["price"], "prev_close": q["prev_close"], "gain_pct": q.get("change_pct"),
        "high": q.get("day_high"), "volume": int(vol), "avg10_volume": int(avg10) if avg10 else None,
        "rvol": rvol, "rvol_basis": basis, "session": session,
        "bid": bid, "ask": ask, "spread_pct": sp["pct"], "spread_state": sp["state"],
        "quote_epoch": q.get("epoch"), "status": status,
        "float_info": fl, "float_shares": (fl or {}).get("float"), "catalyst": None,
    }


def backup_row(sym, quote, now, meta):
    """Only recent trades with a comparable close. Never mix venues' volumes."""
    import radar_data
    try:
        price, prev, stamp = (float(quote[k]) for k in ("price", "prev_close", "epoch"))
        if not all(math.isfinite(v) and v > 0 for v in (price, prev, stamp)):
            return None
        if not 0 <= now.timestamp() - stamp <= RECENT_TRADE_SECONDS:
            return None
        gain = (price / prev - 1) * 100
        if not math.isfinite(gain):
            return None
    except (ValueError, TypeError, KeyError, OverflowError):
        return None
    fl = radar_data.cached_float(sym)
    return dict(symbol=sym, name=meta.get("name", ""), exchange=meta.get("exchange", ""),
                price=price, prev_close=prev, gain_pct=round(gain, 2), quote_epoch=stamp,
                quote_source=quote.get("source") or "Shared market feed",
                session=radar_data.session_of(now)["session"], volume=None, avg10_volume=None,
                high=None, rvol=None, rvol_basis="Price-only backup", spread_pct=None,
                bid=None, ask=None, spread_state="missing", float_info=fl,
                float_shares=(fl or {}).get("float"), catalyst=None, status="")


def apply_stream(row: dict, q: dict, now: datetime) -> bool:
    """Update a scan row from a streamed level-one quote. Returns True if it changed.

    The day's reference (previous close, 10-day volume) stays from the REST
    scan; the stream moves price, bid/ask, volume, high and the derived gain,
    relative volume and spread."""
    try:
        last = float(q.get("last"))
    except (TypeError, ValueError):
        return False
    if last <= 0:
        return False
    t = q.get("trade_ms")
    old_t = (row.get("quote_epoch") or 0)
    if t and old_t and t / 1000 < old_t - 1:      # never step back to an older print
        return False
    prev = row.get("prev_close")
    row["price"] = last
    if prev:
        row["gain_pct"] = round((last / prev - 1) * 100, 2)
    for k in ("bid", "ask"):
        if q.get(k):
            row[k] = float(q[k])
    if q.get("high"):
        row["high"] = max(float(q["high"]), row.get("high") or 0)
    if q.get("volume"):
        row["volume"] = int(q["volume"])
        import radar_data
        rv, basis = radar_data.relative_volume(row["volume"], row.get("avg10_volume"), now,
                                               radar_data.cached_profile(row["symbol"], now))
        if rv is not None:
            row["rvol"], row["rvol_basis"] = rv, basis
    if t:
        row["quote_epoch"] = t / 1000
    import radar_data
    session = radar_data.session_of(now)["session"]
    sp = radar_data.spread(row.get("bid"), row.get("ask"), session=session,
                           quote_epoch=row.get("quote_epoch"), now=now.timestamp())
    row["spread_pct"], row["spread_state"], row["session"] = sp["pct"], sp["state"], session
    row["streamed"] = True
    return True


def detect_running(trail: list[tuple[float, float, int]], row: dict, now: float) -> dict | None:
    """Is this stock moving right now? `trail` is [(t, price, volume)], oldest first.

    spike: +3% in ~2 minutes on 5x a normal minute's volume.
    hod:   a new high of day, +1.5% in ~2 minutes on 3x volume.
    A normal minute is the 10-day average volume / 390 (a regular-session
    minute), so premarket readings are conservative."""
    price, avg10 = row.get("price"), row.get("avg10_volume")
    if not price or not avg10 or not trail:
        return None
    if row.get("spread_state") in ("unreliable", "closed", "stale") or (row.get("spread_pct") or 0) > RUN["max_spread"]:
        return None
    base = next((pt for pt in trail if now - pt[0] <= RUN["window"] + 30), None)
    if not base or now - base[0] < RUN["min_span"] or base[1] <= 0:
        return None
    span_min = (now - base[0]) / 60
    pct = (price / base[1] - 1) * 100
    vol = row.get("volume") or trail[-1][2] or 0
    vol_x = (max(vol - base[2], 0) / span_min) / (avg10 / 390)
    out = {"pct": round(pct, 2), "minutes": round(span_min, 1), "vol_x": round(vol_x, 1), "price": price}
    if pct >= RUN["spike_pct"] and vol_x >= RUN["spike_vol_x"]:
        return dict(out, kind="spike")
    normal = avg10 / 390
    # Fast moves: +x% inside ~60 s and ~2 min (the 2-minute look uses the base above).
    b60 = next((pt for pt in trail if now - pt[0] <= 70), None)
    if b60 and now - b60[0] >= 40 and b60[1] > 0:
        m60 = (now - b60[0]) / 60
        p60 = (price / b60[1] - 1) * 100
        v60 = (max(vol - b60[2], 0) / m60) / normal
        if p60 >= RUN["fast60_pct"] and v60 >= RUN["fast_vol_x"]:
            fast60 = {"pct": round(p60, 2), "minutes": round(m60, 1), "vol_x": round(v60, 1), "price": price}
        else:
            fast60 = None
    else:
        fast60 = None
    # Breakouts first: a fast move that makes a new high is reported as the breakout.
    older = [pt[1] for pt in trail if now - pt[0] >= 30]
    high = row.get("high") or 0
    if (pct >= RUN["hod_pct"] and vol_x >= RUN["hod_vol_x"] and high and price >= high * 0.999
            and older and price > max(older)):
        return dict(out, kind="hod")
    pm = row.get("pm_high")
    if pm and row.get("session") == "regular" and price > pm and older and max(older) <= pm and vol_x >= RUN["hod_vol_x"]:
        return dict(out, kind="pm_high", level=pm)
    fast120 = span_min <= 2.5 and pct >= RUN["fast120_pct"] and vol_x >= RUN["fast_vol_x"]
    if fast120 or fast60:
        # Both windows are kept: each user's settings decide which one counts.
        hit = dict(fast60 or out, kind="fast_60" if fast60 else "fast_120",
                   pct60=(fast60 or {}).get("pct"), vol60=(fast60 or {}).get("vol_x"),
                   pct120=out["pct"] if span_min <= 2.5 else None, vol120=out["vol_x"] if span_min <= 2.5 else None)
        return hit
    # Volume surge: the last minute traded far faster than the minutes before it.
    last = next((pt for pt in trail if now - pt[0] <= 65), None)
    if last and base and last is not base and now - last[0] >= 40 and last[0] - base[0] >= 40:
        rate_now = max(vol - last[2], 0) / ((now - last[0]) / 60)
        rate_before = max(last[2] - base[2], 0) / ((last[0] - base[0]) / 60)
        if rate_now >= RUN["surge_min_x"] * normal and rate_now >= RUN["surge_x"] * max(rate_before, normal * 0.25):
            return dict(out, kind="volume_surge", vol_x=round(rate_now / normal, 1))
    return None


def running_for(x: dict, crit: dict) -> bool:
    """Does a detected move clear this user's early-momentum settings?"""
    if x.get("kind") not in ("fast_60", "fast_120"):
        return True
    vx = crit.get("fast_vol_x", 1.5)
    ok60 = (x.get("pct60") or 0) >= crit.get("fast60_pct", 2.0) and (x.get("vol60") or 0) >= vx
    ok120 = (x.get("pct120") or 0) >= crit.get("fast120_pct", 3.0) and (x.get("vol120") or 0) >= vx
    return ok60 or ok120


def _loose_price(row: dict) -> bool:
    return 0.5 <= (row.get("price") or 0) <= 100


def _loose(row: dict) -> bool:
    """Wide net for what the snapshot keeps; each viewer's criteria narrow it."""
    p, g = row.get("price") or 0, row.get("gain_pct") or 0
    return 0.5 <= p <= 100 and (g >= 3 or (row.get("rvol") or 0) >= 2)


def score(row: dict, crit: dict, halted: set[str] | None = None) -> dict:
    """Five pillars for one row. Unknown data = "nodata", left out of the score."""
    c = crit
    pills = {}
    p = row.get("price")
    pills["price"] = "nodata" if p is None else ("pass" if c["price_min"] <= p <= c["price_max"] else "fail")
    g = row.get("gain_pct")
    pills["gain"] = "nodata" if g is None else ("pass" if g >= c["gain_min"] else "fail")
    r = row.get("rvol")
    pills["rvol"] = "nodata" if r is None else ("pass" if r >= c["rvol_min"] else "fail")
    import radar_data
    info = row.get("float_info") or ({"float": row["float_shares"]} if row.get("float_shares") else None)
    fp = radar_data.float_pillar(info, c["float_max_m"])
    pills["float"] = fp["state"]
    cat = row.get("catalyst")
    if cat and cat.get("lookup_failed"):
        pills["catalyst"] = "nodata"
    elif cat and cat.get("roundup_only"):
        pills["catalyst"] = "fail"
    elif cat is None:
        pills["catalyst"] = "nodata" if row.get("catalyst_checked") is None else "fail"
    else:
        ts = _parse(cat.get("published_at"))
        fresh = ts and datetime.now(timezone.utc) - ts <= timedelta(hours=c["news_hours"])
        pills["catalyst"] = "pass" if fresh else "fail"
    passed = [k for k in PILLARS if pills[k] == "pass"]
    out = dict(row)
    out["pillars"] = pills
    out["float_basis"] = fp["basis"]
    out["float_display"] = fp["shares"]
    # Always out of five: a pillar with no data is shown as unknown and never
    # counts as a pass.
    out["score"] = len(passed)
    out["scored"] = len(PILLARS)
    out["unknown"] = [k for k in PILLARS if pills[k] == "nodata"]
    out["halted"] = bool(halted and row["symbol"] in halted) or row.get("status", "").lower() == "halted"
    # A halted stock can't be traded: it keeps its pillars but is never a match.
    out["full_match"] = not out["halted"] and len(passed) == len(PILLARS)
    out["partial_match"] = not out["full_match"] and all(
        pills[k] == "pass" for k in ("price", "gain", "rvol")) and not any(
        pills[k] == "fail" for k in ("float", "catalyst"))
    return out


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


# ── catalysts ───────────────────────────────────────────────────────────────

# Mover lists name a stock because it moved; they are not a reason it moved.
# "Top US Stock Movers in Today's Session: Gainers and Losers" counted as
# JLHL's catalyst on Dec 7, 2026. Such a headline never passes pillar 5.
# Dec 7 follow-up: "Gap Movers: Stocks Gapping Higher and Lower..." and
# "Unusual Volume Movers in US Stocks..." slipped past the first version, so
# any headline built around "movers" or a list of gapping / unusual-volume
# stocks counts as a list. Company news almost never says "movers".
_ROUNDUP = re.compile(
    r"\bmovers\b|\bgainers\b.{0,15}\blosers\b|\b(top|biggest|notable)\b.{0,40}\b(gainers|losers)\b"
    r"|\bstocks? (gapping|moving|to watch|making (the )?(biggest )?moves|on the move|trading (higher|lower))\b"
    r"|\bgap(ping)? (up|down|higher|lower) (stocks|names)\b|\bunusual (volume|options|activity)\b"
    r"|\b(pre-?market|mid-?day|after-?hours|post-?market) (market )?(gainers|losers|stocks)\b"
    r"|\b\d+ stocks\b",
    re.I)
ROUNDUP_MAX_TICKERS = 4


def is_roundup(story: dict) -> bool:
    """True for mover lists and multi-stock roundups."""
    if _ROUNDUP.search(str(story.get("headline") or "")):
        return True
    return len({str(t).upper() for t in (story.get("tickers") or [])}) > ROUNDUP_MAX_TICKERS

def catalyst_for(sym: str, *, news_for=None, now: datetime | None = None, hours: int = 72) -> dict | None:
    """Newest ticker-tagged headline in the last `hours`, or None. Cached 5 min."""
    hit = _news_cache.get(sym)
    if hit and time.time() - hit[0] < NEWS_TTL:
        return hit[1]
    if news_for is None:
        import intel_engine
        news_for = lambda t: intel_engine.fetch_ticker_news(t, limit=6)
    now = now or datetime.now(timezone.utc)
    best = None
    roundups = 0
    try:
        for s in news_for(sym) or []:
            tags = {str(x).upper() for x in (s.get("tickers") or [])} | {str(s.get("ticker") or "").upper()}
            if sym not in tags:
                continue
            ts = _parse(s.get("published_at"))
            if not ts or now - ts > timedelta(hours=hours) or ts - now > timedelta(minutes=10):
                continue
            if is_roundup(s):
                roundups += 1
                continue
            if best is None or ts > _parse(best["published_at"]):
                best = {"headline": str(s.get("headline") or "")[:200], "source": s.get("source") or "",
                        "url": s.get("url") or "", "published_at": ts.isoformat()}
    except Exception as exc:
        logger.debug("radar news %s: %s", sym, exc)
        # Not cached: retried after NEWS_RETRY. Shown as "lookup failed", never as "no news".
        return {"lookup_failed": True, "error": type(exc).__name__}
    if best is None and roundups:
        # Say why there is no catalyst: it only showed up in mover lists.
        best = {"roundup_only": True, "count": roundups}
    _news_cache[sym] = (time.time(), best)
    return best


# ── halts ───────────────────────────────────────────────────────────────────

def parse_halts(xml_text: str, now: datetime | None = None) -> list[dict]:
    """Nasdaq Trader trade-halt RSS → [{symbol, name, reason, halted_at, resumed_at, active}]."""
    import xml.etree.ElementTree as ET_
    now = now or datetime.now(ET)
    out = []
    try:
        root = ET_.fromstring(xml_text)
    except ET_.ParseError:
        return out

    def val(item, tag):
        for el in item.iter():
            if el.tag.split("}")[-1] == tag:
                return (el.text or "").strip()
        return ""
    for item in root.iter():
        if item.tag.split("}")[-1] != "item":
            continue
        sym = val(item, "IssueSymbol").upper()
        if not sym:
            continue

        def when(d, t):
            if not d or not t:
                return None
            for fmt in ("%m/%d/%Y %H:%M:%S.%f", "%m/%d/%Y %H:%M:%S"):
                try:
                    return datetime.strptime(f"{d} {t}", fmt).replace(tzinfo=ET)
                except ValueError:
                    continue
            return None
        halted = when(val(item, "HaltDate"), val(item, "HaltTime"))
        resumed = when(val(item, "ResumptionDate"), val(item, "ResumptionTradeTime"))
        out.append({"symbol": sym, "name": val(item, "IssueName")[:80], "reason": val(item, "ReasonCode"),
                    "market": val(item, "Market"),
                    "halted_at": halted.isoformat() if halted else None,
                    "resumed_at": resumed.isoformat() if resumed else None,
                    "active": resumed is None or resumed > now})
    return out


HALT_REASONS = {"T1": "News pending", "T2": "News released", "T5": "Single-stock pause",
                "T6": "Extraordinary activity", "T8": "ETF halt", "T12": "Info requested",
                "H4": "Non-compliance", "H9": "Not current in filings", "H10": "SEC suspension",
                "H11": "Regulatory concern", "LUDP": "Volatility pause (LULD)", "LUDS": "Volatility pause (straddle)",
                "MWC1": "Market-wide circuit breaker", "M": "Volatility pause", "IPO1": "IPO not yet trading"}


# ── snapshot files (shared by gunicorn workers) ─────────────────────────────

def _read(path: Path) -> dict | None:
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return None


def _write(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, default=str))
    os.replace(tmp, path)


def snapshot() -> dict:
    return _read(DIR / SNAPSHOT) or {}


def recent_news_rows(snap: dict, now: float) -> dict:
    """Quotes available for measuring a story, including quiet stocks."""
    rows = dict(snap.get("news_quotes") or {})
    rows.update({r["symbol"]: r for r in snap.get("rows") or []})
    return {s: r for s, r in rows.items() if r.get("quote_epoch") and
            0 <= now - r["quote_epoch"] <= RECENT_TRADE_SECONDS}


def freshness(snap: dict, now: float | None = None) -> dict:
    """green / amber / red for the scan as a whole, with the ages behind it."""
    now = now or time.time()
    if snap.get("backup"):
        return {"level": "red", "hot_age": None, "full_age": None}
    hot_age = now - snap["hot_at"] if snap.get("hot_at") else None
    full_age = now - snap["full_at"] if snap.get("full_at") else None
    if hot_age is None or full_age is None:
        level = "red"
    elif hot_age <= FRESH["hot_green"] and full_age <= FRESH["full_green"]:
        level = "green"
    elif hot_age <= FRESH["hot_amber"] and full_age <= FRESH["full_amber"]:
        level = "amber"
    else:
        level = "red"
    return {"level": level, "hot_age": round(hot_age, 1) if hot_age is not None else None,
            "full_age": round(full_age, 1) if full_age is not None else None}


def view(crit: dict, snap: dict | None = None, *, only_matches: bool = False, limit: int = 80,
         mode: str = "five") -> dict:
    """What /api/radar/scan returns: the snapshot scored against one scanner's criteria."""
    snap = snapshot() if snap is None else snap
    crit = crit if "modes" in crit else clean_criteria(crit)
    mode = mode if mode in MODE_KEYS else "five"
    mc = mode_criteria(crit, mode)
    halts = snap.get("halts") or []
    active = {h["symbol"] for h in halts if h.get("active")}
    every = snap.get("rows") or []
    sample = []
    if snap.get("backup"):
        now = time.time()
        def current(row):
            return 0 <= now - (row.get("quote_epoch") or 0) <= RECENT_TRADE_SECONDS
        every = [r for r in every if current(r)]
        sample = [r for r in snap.get("sample", []) if current(r) and
                  mc["price_min"] <= r["price"] <= mc["price_max"]][:6]
        if now - (snap.get("written_at") or 0) > RECENT_TRADE_SECONDS:
            snap = dict(snap, quoted_count=0, status="Backup quotes expired · waiting for updates")
    counts = {}
    for m in MODE_KEYS:
        scored_m = [score(r, mode_criteria(crit, m), active) for r in every] if m != mode else None
        if scored_m is not None:
            counts[m] = {"label": MODE_LABELS[m], "full": sum(1 for r in scored_m if r["full_match"]),
                         "partial": sum(1 for r in scored_m if r["partial_match"])}
    rows = [score(r, mc, active) for r in every]
    counts[mode] = {"label": MODE_LABELS[mode], "full": sum(1 for r in rows if r["full_match"]),
                    "partial": sum(1 for r in rows if r["partial_match"])}
    rows = [r for r in rows if r["score"] >= 2 or r["halted"] or r.get("running")]
    if only_matches:
        rows = [r for r in rows if r["full_match"]]
    rows.sort(key=lambda r: (not r["full_match"], not r.get("running"), -r["score"], -(r.get("gain_pct") or 0)))
    from exchange_schedule import session_status
    import radar_data
    sess = session_status()
    health = dict(snap.get("health") or {})
    try:
        import radar_news
        st = radar_news.status()
        configured = {"news_stream": st.get("configured", False)}
        if st.get("last_ok") or st.get("last_error_at"):
            health["news_stream"] = {"last_ok": st.get("last_ok"), "last_error": st.get("last_error_at"),
                                     "error": st.get("error"),
                                     "note": "connected" if st.get("connected") else "reconnecting"}
    except Exception:
        configured = {}
    return {
        "backup": bool(snap.get("backup")), "sample": sample if not rows and not only_matches else [],
        "quote_notice": snap.get("quote_notice"),
        "mode": snap.get("mode") or MODE, "source": snap.get("source") or SOURCE_LABEL,
        "session": sess, "freshness": freshness(snap),
        "board": radar_data.board_state(snap, session=sess.get("session")),
        "sources": radar_data.source_states(health, session=sess.get("session"), configured=configured),
        "partials": sum(1 for r in rows if r.get("partial_match")),
        "full_at": snap.get("full_at"), "hot_at": snap.get("hot_at"),
        "universe": snap.get("universe_count") or 0, "quoted": snap.get("quoted_count") or 0,
        "status": snap.get("status") or ("waiting for the first scan" if not snap else "ok"),
        "criteria": crit, "scanner": mode, "scanner_criteria": mc, "scanners": {m: counts[m] for m in MODE_KEYS},
        "rows": rows[:limit], "matches": sum(1 for r in rows if r["full_match"]),
        "top_gainers": _top_gainers(every, mc),
        "risk_board": _risk_board(every, mc),
        "halts": sorted(halts, key=lambda h: h.get("halted_at") or "", reverse=True)[:30],
        "float_source": snap.get("float_source"),
        "running": [x for x in snap.get("running") or []
                    if x.get("price") is not None and mc["price_min"] <= x["price"] <= mc["price_max"]
                    and running_for(x, crit)][:12],
    }


def _top_gainers(rows: list[dict], mc: dict, n: int = 10) -> list[dict]:
    """Biggest gainers in the scanner's price range for the current session."""
    keep = [r for r in rows if r.get("gain_pct") is not None and r.get("price") is not None
            and mc["price_min"] <= r["price"] <= mc["price_max"]]
    keep.sort(key=lambda r: -r["gain_pct"])
    return [{"symbol": r["symbol"], "name": r.get("name") or "", "price": r["price"], "gain_pct": r["gain_pct"],
             "rvol": r.get("rvol"), "volume": r.get("volume"), "session": r.get("session"),
             "has_news": bool((r.get("catalyst") or {}).get("headline"))} for r in keep[:n]]


def _risk_board(rows: list[dict], mc: dict, n: int = 12) -> list[dict]:
    """Stocks on the board whose own quote data carries a risk flag."""
    import radar_risk
    out = []
    for r in rows:
        if r.get("price") is None or not mc["price_min"] <= r["price"] <= mc["price_max"]:
            continue
        flags = radar_risk.market_risks(r)
        if flags:
            out.append({"symbol": r["symbol"], "price": r["price"], "gain_pct": r.get("gain_pct"),
                        "flags": [{"kind": f["kind"], "level": f["level"], "why": f["why"]} for f in flags]})
    out.sort(key=lambda x: (not any(f["level"] == "danger" for f in x["flags"]), -(x["gain_pct"] or 0)))
    return out[:n]


# ── the loop (leader worker only) ───────────────────────────────────────────

CLOSED_RETRY = 600          # seconds between closed-market board attempts


class Scanner:
    """Holds the latest row per symbol between passes."""

    def __init__(self, *, quotes=None, universe=None, news_for=None, halts_fetch=None, clock=time.time,
                 add=None, push=None, pace: float | None = None, news_async: bool = False):
        import schwab
        self._quote_failed = False
        self.backup_enabled = quotes is None
        self.backup_at = self.backup_cursor = 0
        self.backup_rows = {}
        self.backup_pending = []
        self.quotes = quotes or (lambda syms: schwab.fetch_quotes(syms, fields=QUOTE_FIELDS))
        self.universe = universe or load_universe
        self.news_for = news_for
        self.halts_fetch = halts_fetch or (lambda: _http_get(HALTS_URL, timeout=10))
        self.clock = clock
        self.add, self.push = add, push
        self.rows: dict[str, dict] = {}
        self.meta: dict[str, dict] = {}
        self.full_at = self.hot_at = self.halts_at = 0.0
        self.closed_try = 0.0
        self.cursor = 0                     # where the whole-market pass resumes
        self.full_syms: list[str] = []
        self.full_got = 0
        self.news_async = news_async
        self.streaming = news_async          # live loop only: share the Schwab streamer
        self.stream_at = 0.0
        self._depth_kick = 0.0
        self.trail: dict[str, list[tuple[float, float, int]]] = {}
        self.running: dict[str, dict] = {}
        self._touched: set[str] = set()
        self.run_alerted: dict[str, float] = {}
        self._news_thread: threading.Thread | None = None
        self.halts: list[dict] = []
        self.status = "starting"
        import radar_data
        self.health = radar_data.Health(clock)
        self.enrich_fns = {}                 # tests inject float / profile fetchers
        self.news_index = None               # live loop: radar_news.index (stream stories)
        self.pm_high: dict[str, float] = {}  # premarket high seen per symbol (reset daily)
        self.pm_day = ""
        self.perf_at = 0.0
        self._tracked: tuple[float, set] = (0.0, set())
        self._enrich_thread: threading.Thread | None = None
        # A short gap between Schwab batches keeps a whole-market pass (~28
        # calls) well inside the 120/minute limit the rest of the app shares.
        self.pace = (0.25 if quotes is None else 0.0) if pace is None else pace

    def _quote(self, syms: list[str], now: datetime) -> int:
        n = 0
        self._quote_failed = False
        for i in range(0, len(syms), BATCH):
            before = n
            if i and self.pace:
                time.sleep(self.pace)
            try:
                got = self.quotes(syms[i:i + BATCH]) or {}
            except Exception as exc:
                self.health.fail("quotes", f"{type(exc).__name__}: {exc}")
                got = {}
            if not got:
                self._quote_failed = True
                self.health.fail("quotes", "Schwab returned no quotes (backing off or not connected)")
                return n          # stop this batch while Schwab backs off
            self.health.ok("quotes")
            for sym, entry in got.items():
                row = row_from_quote(sym, entry, now, self.meta.get(sym))
                if row:
                    old = self.rows.get(sym)
                    if old:      # keep the catalyst and float found earlier
                        row["catalyst"], row["catalyst_checked"] = old.get("catalyst"), old.get("catalyst_checked")
                        row["catalyst_failed"] = old.get("catalyst_failed")
                        if not row.get("float_info") and old.get("float_info"):
                            row["float_info"], row["float_shares"] = old["float_info"], old.get("float_shares")
                    self.rows[sym] = row
                    self._touched.add(sym)
                    n += 1
            if n == before:
                self._quote_failed = True
                self.health.fail("quotes", "No usable quotes in batch")
                return n
        return n

    def full_pass(self) -> int:
        """The whole market in one go (closed-market board, tests)."""
        self.cursor, self.full_syms = 0, []
        n = 0
        while True:
            got, done = self.full_step(10 ** 6)
            n += got
            if done or not got:
                return n

    def full_step(self, max_batches: int = FULL_STEP) -> tuple[int, bool]:
        """Up to `max_batches` Schwab calls of the whole-market pass.

        Returns (rows quoted, pass finished). Splitting the pass lets the movers
        be re-quoted between pieces instead of waiting ~30 s for all of it."""
        if self.cursor == 0 or not self.full_syms:
            uni = self.universe()
            self.meta = {u["symbol"]: u for u in uni}
            self.full_syms = [u["symbol"] for u in uni]
            self.cursor, self.full_got = 0, 0
            if not uni:
                self.status = "no symbol list yet"
                return 0, False
        chunk = self.full_syms[self.cursor:self.cursor + BATCH * max_batches]
        n = self._quote(chunk, datetime.now(timezone.utc))
        if not n or self._quote_failed:
            self.status = "Schwab quotes unavailable"
            return 0, False
        if self.backup_at:
            self.backup_at = self.backup_cursor = 0
            self.backup_rows.clear()
            self.backup_pending.clear()
            self.status = "Refreshing Schwab quotes"
        self.cursor += len(chunk)
        self.full_got += n
        if self.cursor >= len(self.full_syms):
            self.cursor = 0
            self.full_at = self.clock()
            self.status = "ok"
            return n, True
        return n, False

    def tracked(self) -> set[str]:
        """Symbols with an alert under an hour old: kept on the fast re-quote list
        so their 1/5/15/30/60-minute results are measured."""
        at, syms = self._tracked
        if self.clock() - at >= 30:
            try:
                import radar_alerts
                syms = radar_alerts.tracked_symbols(self.clock())
            except Exception as exc:
                logger.debug("radar tracked: %s", exc)
                syms = set()
            self._tracked = (self.clock(), syms)
        return syms

    def measure(self) -> int:
        """Fill alert checkpoints from the prices just seen (every 15 s)."""
        if self.clock() - self.perf_at < 15:
            return 0
        self.perf_at = self.clock()
        syms = self.tracked()
        if not syms:
            return 0
        try:
            import radar_alerts
            prices = {s: self.rows[s]["price"] for s in syms if s in self.rows and self.rows[s].get("price")}
            return radar_alerts.update(prices, self.clock())
        except Exception as exc:
            logger.debug("radar measure: %s", exc)
            return 0

    def hot_pass(self) -> int:
        hot = sorted((r for r in self.rows.values() if _loose(r)),
                     key=lambda r: -(r.get("gain_pct") or 0))[:HOT_MAX]
        extra = [s for s in self.tracked() if s not in {r["symbol"] for r in hot}][:50]
        if not hot and not extra:
            self.hot_at = self.clock()
            return 0
        n = self._quote([r["symbol"] for r in hot] + extra, datetime.now(timezone.utc))
        if n:
            self.hot_at = self.clock()
        return n

    def check_news(self, crit: dict | None = None) -> int:
        """Catalyst lookups for movers that already pass price, gain and volume."""
        crit = crit or DEFAULTS
        now = self.clock()
        # Stories already received from the live news stream answer the catalyst
        # pillar at once, for every stock on the board, with no lookup.
        if self.news_index is not None:
            try:
                idx = self.news_index()
            except Exception as exc:
                logger.debug("radar news index: %s", exc)
                idx = {}
            for sym, cat in (idx or {}).items():
                live = self.rows.get(sym)
                if live is not None:
                    live["catalyst"], live["catalyst_checked"] = cat, now
        # Only stocks never checked or checked more than NEWS_TTL ago: each lookup
        # is a network call, and re-checking all of them every pass slowed Radar.
        # Every stock in the price range that is stirring (gain or volume),
        # not only the ones already up big: news is checked before the move.
        todo = [r for r in list(self.rows.values())
                if score(r, crit)["pillars"]["price"] == "pass"
                and ((r.get("gain_pct") or 0) >= min(2.0, crit["gain_min"] / 2) or (r.get("rvol") or 0) >= 2)
                and now - (r.get("catalyst_checked") or 0) >= NEWS_TTL
                and now - (r.get("catalyst_failed") or 0) >= NEWS_RETRY]
        todo.sort(key=lambda r: -(r.get("gain_pct") or 0))
        n = 0
        for r in todo[:NEWS_PER_PASS]:
            cat = catalyst_for(r["symbol"], news_for=self.news_for)
            live = self.rows.get(r["symbol"], r)      # a quote pass may have replaced the row meanwhile
            if cat and cat.get("lookup_failed"):
                live["catalyst_failed"] = self.clock()
                if not live.get("catalyst_checked"):
                    live["catalyst"] = cat
                self.health.fail("news_lookup", f"{r['symbol']}: {cat.get('error')}")
            else:
                live["catalyst"], live["catalyst_checked"] = cat, self.clock()
                self.health.ok("news_lookup")
            n += 1
        return n

    def candidates(self) -> list[dict]:
        """Stocks worth enriching: in the loose price band and stirring."""
        rows = [r for r in self.rows.values() if _loose(r) or r["symbol"] in self.running]
        rows.sort(key=lambda r: -((r.get("gain_pct") or 0) + 3 * min(r.get("rvol") or 0, 10)))
        return rows[:ENRICH_TOP]

    def enrich(self) -> int:
        """Float / shares outstanding and same-time-of-day volume for candidates."""
        import radar_data
        float_fn = self.enrich_fns.get("float") or radar_data.float_for
        profile_fn = self.enrich_fns.get("profile") or radar_data.profile_for
        now = datetime.now(timezone.utc)
        done = 0
        need_float = [r for r in self.candidates() if not r.get("float_info")][:ENRICH_PER_PASS]
        for r in need_float:
            info = float_fn(r["symbol"])
            live = self.rows.get(r["symbol"], r)
            live["float_info"], live["float_shares"] = info, (info or {}).get("float")
            if info and (info.get("float") or info.get("outstanding")):
                self.health.ok("float", info.get("source") or info.get("outstanding_source") or "")
            elif info is not None:
                self.health.fail("float", f"{r['symbol']}: no float or shares outstanding found")
            done += 1
        need_prof = [r for r in self.candidates() if not r.get("profile_checked")][:ENRICH_PER_PASS]
        for r in need_prof:
            prof = profile_fn(r["symbol"], now)
            live = self.rows.get(r["symbol"], r)
            live["profile_checked"] = self.clock()
            if prof:
                rv, basis = radar_data.relative_volume(live.get("volume"), live.get("avg10_volume"), now, prof)
                if rv is not None:
                    live["rvol"], live["rvol_basis"] = rv, basis
                self.health.ok("profile", f"{prof['sessions']} sessions")
            done += 1
        return done

    def kick_enrich(self) -> None:
        if not self.news_async:
            self.enrich()
            return
        if self._enrich_thread and self._enrich_thread.is_alive():
            return

        def run():
            try:
                self.enrich()
            except Exception as exc:
                logger.debug("radar enrich: %s", exc)
        self._enrich_thread = threading.Thread(target=run, name="radar-enrich", daemon=True)
        self._enrich_thread.start()

    def stream_hot(self) -> int:
        """Hand the movers to the shared streamer; fold its quotes into the rows."""
        import market_depth
        hot = sorted((r for r in self.rows.values() if _loose(r)),
                     key=lambda r: -(r.get("gain_pct") or 0))[:STREAM_MAX]
        market_depth.publish_radar_hot([r["symbol"] for r in hot])
        if self.clock() - self._depth_kick > 30:      # starts the streamer if no worker runs it
            self._depth_kick = self.clock()
            market_depth.ensure_started()
        d = market_depth.radar_quotes(STREAM_FRESH)
        quotes = d.get("quotes") or {}
        if quotes:
            self.health.ok("stream", f"{len(quotes)} symbols")
        now = datetime.now(timezone.utc)
        hits = [sym for sym, q in quotes.items() if sym in self.rows and apply_stream(self.rows[sym], q, now)]
        self._touched.update(hits)
        n = len(hits)
        if quotes:
            self.stream_at = float(d.get("at") or 0)
        return n

    def track(self, syms) -> None:
        """Add the latest price/volume of `syms` to their trails; flag runners."""
        now = self.clock()
        day = datetime.now(ET).date().isoformat()
        if day != self.pm_day:
            self.pm_day, self.pm_high = day, {}
        for sym in syms:
            row = self.rows.get(sym)
            if not row or not row.get("price") or not _loose_price(row):
                continue
            tr = self.trail.setdefault(sym, [])
            if tr and now - tr[-1][0] < 1:
                tr[-1] = (now, row["price"], int(row.get("volume") or 0))
            else:
                tr.append((now, row["price"], int(row.get("volume") or 0)))
            while tr and now - tr[0][0] > TRAIL_KEEP:
                tr.pop(0)
            if row.get("session") == "pre_market":
                self.pm_high[sym] = max(self.pm_high.get(sym) or 0, row["price"])
            if self.pm_high.get(sym):
                row["pm_high"] = self.pm_high[sym]
            hit = detect_running(tr, row, now)
            if hit:
                prev = self.running.get(sym)
                hit["since"] = prev["since"] if prev and now - prev["at"] <= RUN["keep"] else now
                hit["at"] = now
                self.running[sym] = hit
        for h in self.halts:
            row = self.rows.get(h.get("symbol"))
            if (h.get("active") and str(h.get("reason") or "").upper().startswith("LUD") and row
                    and (row.get("gain_pct") or 0) >= 5 and _loose_price(row)):
                prev = self.running.get(row["symbol"])
                self.running[row["symbol"]] = {"kind": "halt_up", "pct": row.get("gain_pct"), "minutes": None,
                                               "vol_x": None, "price": row.get("price"),
                                               "since": prev["since"] if prev else now, "at": now}
            resumed = h.get("resumed_at") and not h.get("active")
            if resumed and row and _loose_price(row):
                rt = _parse(h["resumed_at"])
                if rt and 0 <= datetime.now(timezone.utc).timestamp() - rt.timestamp() <= 300:
                    prev = self.running.get(row["symbol"])
                    if not prev or prev.get("kind") in ("halt_up", "resumed"):
                        self.running[row["symbol"]] = {"kind": "resumed", "pct": row.get("gain_pct"), "minutes": None,
                                                       "vol_x": None, "price": row.get("price"),
                                                       "reason": h.get("reason"),
                                                       "since": prev["since"] if prev else now, "at": now}
        for sym in [k for k, v in self.running.items() if now - v["at"] > RUN["keep"]]:
            del self.running[sym]

    def kick_news(self) -> None:
        """News lookups off the quote path: in the background when running live."""
        if not self.news_async:
            self.check_news()
            return
        if self._news_thread and self._news_thread.is_alive():
            return

        def run():
            try:
                self.check_news()
            except Exception as exc:
                logger.debug("radar news: %s", exc)
        self._news_thread = threading.Thread(target=run, name="radar-news", daemon=True)
        self._news_thread.start()

    def poll_halts(self) -> None:
        if self.clock() - self.halts_at < HALTS_EVERY:
            return
        self.halts_at = self.clock()
        try:
            self.halts = parse_halts(self.halts_fetch())
            self.health.ok("halts")
        except Exception as exc:
            logger.debug("radar halts: %s", exc)
            self.health.fail("halts", f"{type(exc).__name__}: {exc}")

    def backup_snapshot(self):
        """Separate, non-alerting scan during broker outages. Rotate batches even
        when a thin premarket batch has no prints. Prioritize names in the news."""
        import market_engine
        now = self.clock()
        if self.backup_at and now - self.backup_at < HOT_EVERY:
            return None
        # Never resume a half-finished primary pass or carry volume trails
        # across an outage. Rebuild the full board when Schwab returns.
        self.cursor = self.full_at = self.hot_at = self.stream_at = 0
        self.rows.clear()
        self.trail.clear()
        self.running.clear()
        self._touched.clear()
        self.backup_at = now
        symbols = self.full_syms[self.backup_cursor:self.backup_cursor + 600]
        self.backup_cursor = (self.backup_cursor + len(symbols)) % len(self.full_syms)
        news = {}
        try:
            if self.news_index:
                news = self.news_index()
        except Exception as exc:
            logger.debug("Backup news index: %s", type(exc).__name__)
        priority = list(dict.fromkeys([s for s in news if s in self.meta][:40] +
                                      [s for s, r in self.backup_rows.items() if _loose(r)][:40]))
        # The shared nonblocking quote service returns the previous refresh.
        # Revisit a small batch on the next tick even on a quiet news day.
        shared = list(dict.fromkeys(priority + self.backup_pending + symbols[:10]))
        self.backup_pending = symbols[:10]
        symbols = list(dict.fromkeys(priority + symbols))
        for provider, batch in ((market_engine.live_quotes, shared), (market_engine._alpaca_snapshots, symbols)):
            if not batch:
                continue
            try:
                for sym, q in provider(batch).items():
                    if sym not in self.meta:
                        continue
                    row = backup_row(sym, q, datetime.fromtimestamp(self.clock(), timezone.utc), self.meta[sym])
                    if row and row["quote_epoch"] >= self.backup_rows.get(sym, {}).get("quote_epoch", 0):
                        self.backup_rows[sym] = row
            except Exception as exc:
                logger.debug("Radar backup quotes: %s", type(exc).__name__)
        now = self.clock()
        self.backup_rows = {s: r for s, r in self.backup_rows.items()
                            if s in self.meta and now - r["quote_epoch"] <= RECENT_TRADE_SECONDS}
        for sym, row in self.backup_rows.items():
            row["catalyst"] = news.get(sym)
        movers = sorted((r for r in self.backup_rows.values() if _loose(r)),
                        key=lambda r: -r["gain_pct"])[:SNAPSHOT_KEEP]
        sources = sorted({r["quote_source"] for r in self.backup_rows.values()})
        import schwab
        reason = schwab.market_data_status().get("last_error")
        notice = {"HTTP 401": "The shared Schwab connection needs to be renewed.",
                  "HTTP 403": "Schwab denied market data access.",
                  "HTTP 429": "Schwab rate limit reached.",
                  "Schwab not connected": "The shared Schwab quote feed is disconnected."}.get(reason)
        recent = sorted((r for r in self.backup_rows.values() if _loose_price(r)),
                        key=lambda r: -r["quote_epoch"])[:60]
        sample = [{k: r[k] for k in ("symbol", "price", "gain_pct", "quote_epoch", "quote_source")}
                  for r in recent]
        snap = dict(mode=MODE, backup=True, sample=sample, quote_notice=notice, source=" + ".join(sources) or "Awaiting quotes",
                    full_at=None, hot_at=None, written_at=now, universe_count=len(self.meta),
                    quoted_count=len(self.backup_rows), rows=movers, halts=self.halts, running=[],
                    status="Limited quotes · scan alerts paused" if sources else "Quotes unavailable · retrying",
                    health=self.health.dump(), news_quotes=self.news_quotes(self.backup_rows, news))
        _write(DIR / SNAPSHOT, snap)
        return snap

    def news_quotes(self, rows, news):
        # A quiet stock is deliberately absent from the momentum table. It still
        # needs a price for the news filter and the before-the-move calculation.
        return {s: {k: rows[s].get(k) for k in ("name", "price", "gain_pct", "volume", "quote_epoch")}
                for s in list(news)[:300] if s in rows and
                0 <= self.clock() - (rows[s].get("quote_epoch") or 0) <= RECENT_TRADE_SECONDS}

    def write(self) -> dict:
        keep = sorted((r for r in self.rows.values() if _loose(r) or r["symbol"] in self.running),
                      key=lambda r: -(r.get("gain_pct") or 0))[:SNAPSHOT_KEEP]
        keep = [dict(r, running=self.running.get(r["symbol"])) if r["symbol"] in self.running else r for r in keep]
        live = self.stream_at and self.clock() - self.stream_at <= STREAM_FRESH
        hot_at = max(self.hot_at, self.stream_at) if live else self.hot_at
        snap = {"mode": MODE, "source": STREAM_LABEL if live else SOURCE_LABEL, "full_at": self.full_at or None,
                "hot_at": hot_at or None, "streaming": bool(live), "universe_count": len(self.meta),
                "quoted_count": len(self.rows), "status": self.status, "rows": keep,
                "halts": self.halts, "float_source": "Yahoo float, else SEC shares outstanding",
                "health": self.health.dump(), "written_at": self.clock(),
                "running": [dict(v, symbol=k) for k, v in sorted(self.running.items(), key=lambda kv: -kv[1]["at"])]}
        snap["news_quotes"] = self.news_quotes(self.rows, (s for s, r in self.rows.items() if r.get("catalyst")))
        _write(DIR / SNAPSHOT, snap)
        return snap

    def alert(self, snap: dict, users: dict[int, dict] | None = None) -> int:
        """Inbox + push the first time a stock becomes a full match today."""
        if freshness(snap, self.clock())["level"] == "red":
            return 0
        import notify_inbox
        add = self.add or notify_inbox.add
        users = alert_users() if users is None else users
        sent = 0
        day = notify_inbox._et_day(datetime.now(timezone.utc))
        for uid, crit in users.items():
            for mode in MODE_KEYS:
                if not mode_criteria(crit, mode).get("alerts"):
                    continue
                for r in view(crit, snap, only_matches=True, mode=mode)["rows"]:
                    if r["halted"]:
                        continue
                    sent += self._alert_match(uid, mode, r, day, add)
            if crit.get("momentum_alerts", True):
                sent += self._alert_running(uid, crit, snap, add)
        return sent

    def _deliver(self, uid, title, body, sym, key, add, payload) -> bool:
        if not add("radar", title, body, url=f"/radar?focus={sym}", ticker=sym, severity="watch", user_id=uid, key=key):
            return False
        try:
            push = self.push
            if push is None:
                import browser_push
                push = lambda u, p: browser_push.send_to_user(int(u), p, record=False)
            push(uid, payload)
        except Exception as exc:
            logger.debug("radar push: %s", exc)
        return True

    def _log(self, uid, kind, mode, r, title, key, extra=None) -> None:
        try:
            import radar_alerts
            cat = r.get("catalyst") or {}
            radar_alerts.record(user_id=uid, kind=kind, mode=mode, symbol=r["symbol"], price=r.get("price"),
                                at=self.clock(), title=title, session=r.get("session"), rvol=r.get("rvol"),
                                spread_pct=r.get("spread_pct"), catalyst=cat.get("label") or ("news" if cat.get("headline") else None),
                                catalyst_score=cat.get("score"), pillar_score=r.get("score"), key=key,
                                **(extra or {}))
        except Exception as exc:
            logger.debug("radar alert log: %s", exc)

    def _alert_match(self, uid, mode, r, day, add) -> int:
        gain = f"{r['gain_pct']:+.1f}%" if r.get("gain_pct") is not None else ""
        why = f"{r['score']}/5 pillars"
        label = MODE_LABELS[mode]
        title = (f"📡 {r['symbol']} {gain} · ${r['price']:.2f} · {why}" if mode == "five"
                 else f"📡 {label} · {r['symbol']} {gain} · ${r['price']:.2f} · {why}")
        cat = (r.get("catalyst") or {}).get("headline") or ""
        rv = r.get("rvol")
        body = (f"Rel. volume {rv:.1f}x. " if rv is not None else "") + cat
        key = f"radar|{r['symbol']}|{day}" if mode == "five" else f"radar|{mode}|{r['symbol']}|{day}"
        payload = {"title": f"📡 {label} · {r['symbol']} {gain}", "body": f"${r['price']:.2f} · {why}",
                   "url": f"/radar?focus={r['symbol']}", "tag": f"radar-{mode}-{r['symbol']}"}
        if self._deliver(uid, title, body, r["symbol"], key, add, payload):
            self._log(uid, "match", mode, r, title, key)
            return 1
        return 0

    def _alert_running(self, uid, crit, snap, add) -> int:
        """⚡ alerts for stocks moving right now: at most one per stock per kind per cooldown."""
        import notify_inbox
        sent = 0
        now = self.clock()
        cooldown = max(60, int(crit.get("cooldown_min", 15)) * 60)
        bucket = int(now // cooldown)
        rows = {r["symbol"]: r for r in snap.get("rows") or []}
        for x in view(crit, snap)["running"]:
            sym, kind = x["symbol"], x["kind"]
            fam = RUN_FAMILY.get(kind, kind)
            if now - (self.run_alerted.get(f"{uid}|{sym}|{fam}") or 0) < cooldown:
                continue
            if kind == "halt_up":
                what = f"halted on the way up (volatility pause) · {x['pct']:+.1f}% today"
            elif kind == "resumed":
                what = f"trading resumed after a halt ({x.get('reason') or 'halt'}) · {(x.get('pct') or 0):+.1f}% today"
            elif kind == "pm_high":
                what = (f"broke the premarket high ${x.get('level', 0):.2f} · {x['pct']:+.1f}% in {x['minutes']:.0f} min "
                        f"on {x['vol_x']:.0f}x normal volume")
            elif kind == "volume_surge":
                what = f"volume surge: last minute at {x['vol_x']:.0f}x a normal minute"
            else:
                mins = x["minutes"] * 60
                span = f"{mins:.0f} s" if mins < 90 else f"{x['minutes']:.0f} min"
                what = (f"{x['pct']:+.1f}% in {span} on {x['vol_x']:.0f}x normal volume"
                        + (" · new high of day" if kind == "hod" else ""))
            title = f"⚡ {sym} {RUN_KINDS.get(kind, 'running').lower()} · ${x['price']:.2f}"
            if kind == "spike":
                title = f"⚡ {sym} running · ${x['price']:.2f}"
            key = f"radar-run|{sym}|{fam}|{notify_inbox._et_day(datetime.now(timezone.utc))}|{bucket}"
            payload = {"title": title, "body": what, "url": f"/radar?focus={sym}", "tag": f"radar-run-{sym}"}
            if self._deliver(uid, title, what[:1].upper() + what[1:], sym, key, add, payload):
                self.run_alerted[f"{uid}|{sym}|{fam}"] = now
                sent += 1
                r = dict(rows.get(sym) or {"symbol": sym}, price=x["price"])
                self._log(uid, kind, None, r, title, key)
        return sent

    def tick(self) -> dict | None:
        """One step: whatever is due (full pass, hot pass, halts, news), then write."""
        from exchange_schedule import session_status
        now = self.clock()
        if session_status()["session"] == "closed":
            # After a restart (every deploy) the board is empty. Build it once from
            # the closing quotes so the page isn't blank until 4:00 ET; no alerts.
            if not self.rows and now - self.closed_try >= CLOSED_RETRY:
                self.closed_try = now
                if self.full_pass():
                    self.poll_halts()
                    self.check_news()
                    self.kick_enrich()
            if self.rows:
                at = datetime.fromtimestamp(self.full_at, ET).strftime("%-I:%M %p") if self.full_at else ""
                self.status = "market closed · board from " + at + " ET" if at else "market closed"
                return self.write()
            return None
        if self.backup_at and now - self.backup_at < HOT_EVERY:
            return None
        did = False
        # Movers first, every HOT_EVERY seconds, even in the middle of a whole-market pass.
        if self.rows and now - self.hot_at >= HOT_EVERY:
            self.hot_pass()
            if self._quote_failed and self.full_syms and self.backup_enabled:
                self.poll_halts()
                return self.backup_snapshot()
            did = True
        if self.cursor or now - self.full_at >= FULL_EVERY:
            got, _ = self.full_step()
            if not got and self.full_syms and self.backup_enabled:
                self.poll_halts()
                return self.backup_snapshot()
            did = True
        # Streamed quotes last, so a polled quote never overwrites a newer streamed print.
        if self.streaming and self.rows:
            try:
                if self.stream_hot():
                    did = True
            except Exception as exc:
                logger.debug("radar stream: %s", exc)
        if not did:
            return None
        self.poll_halts()
        self.track(self._touched)
        self._touched = set()
        self.kick_news()
        self.kick_enrich()
        snap = self.write()
        try:
            self.alert(snap)
        except Exception as exc:
            logger.debug("radar alert: %s", exc)
        self.measure()
        return snap


def loop() -> None:
    lock_path = DIR / "leader.lock"
    DIR.mkdir(parents=True, exist_ok=True)
    fh = open(lock_path, "a+")
    while True:
        try:
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            break
        except OSError:
            time.sleep(30)
    scanner = Scanner(news_async=True)
    try:
        import radar_news
        scanner.news_index = lambda: radar_news.index(72)
        radar_news.start_background(on_new=_on_news)
    except Exception as exc:
        logger.warning("radar news stream: %s", exc)
    while True:
        try:
            scanner.tick()
        except Exception as exc:
            logger.warning("radar loop: %s", exc)
        time.sleep(1)


def news_alert_text(item: dict) -> tuple[str, str]:
    """Title and body in the BREAKING NEWS format. Unknowns are written as unknown."""
    def money(v):
        return f"${v:.2f}" if v is not None else "unknown"
    fl = item.get("float") or None
    flt = (f"{fl / 1e6:.1f}M" if fl else
           f"≤{item['outstanding'] / 1e6:.1f}M (shares outstanding)" if item.get("outstanding") else "unknown")
    age = item.get("age_s")
    title = f"BREAKING NEWS · {item['lead']} · {item.get('label') or 'News'} · {item.get('score')}/100"
    lines = [f"Price: {money(item.get('price'))}",
             f"Change: {item['gain_pct']:+.1f}%" if item.get("gain_pct") is not None else "Change: unknown",
             f"Relative volume: {item['rvol']:.1f}x" if item.get("rvol") is not None else "Relative volume: unknown",
             f"Free float: {flt}",
             f"News age: {age}s" if age is not None and age < 120 else (f"News age: {age // 60} min" if age is not None else "News age: unknown"),
             f"Catalyst: {item.get('label')} ({item.get('direction')})",
             f"Spread: {item['spread_pct']:.2f}%" if item.get("spread_pct") is not None else "Spread: unknown",
             f"Dilution risk: {item.get('dilution') or 'unknown'}",
             item.get("headline") or ""]
    return title, " · ".join(lines)


def alert_news(story: dict, *, users=None, add=None, push=None, snap=None, now=None) -> int:
    """Alert users whose settings this fresh story clears. Never waits on AI."""
    import radar_news
    import notify_inbox
    a = story.get("analysis") or {}
    if story.get("recycled_of") or story.get("commentary") or not story.get("symbols"):
        return 0
    now = now or datetime.now(timezone.utc)
    snap = snapshot() if snap is None else snap
    rows = recent_news_rows(snap, now.timestamp())
    item = radar_news.feed_item(story, rows, now)
    if item["price"] is None:
        p0 = ((story.get("prices") or {}).get(item["lead"]) or {})
        item["price"], item["gain_pct"] = p0.get("price"), p0.get("gain_pct")
    users = alert_users() if users is None else users
    add = add or notify_inbox.add
    sent = 0
    for uid, crit in users.items():
        if not crit.get("news_alerts") or (a.get("score") or 0) < crit.get("news_min_score", 60):
            continue
        p = item["price"]
        ranges = [mode_criteria(crit, m) for m in MODE_KEYS]
        if p is None or not any(m["price_min"] <= p <= m["price_max"] for m in ranges):
            continue
        title, body = news_alert_text(item)
        key = f"radar-news|{story['id']}"
        if add("radar", title, body, url=f"/radar?focus={item['lead']}", ticker=item["lead"], severity="watch",
               user_id=uid, key=key):
            sent += 1
            try:
                if push is None:
                    import browser_push
                    push = lambda u, pl: browser_push.send_to_user(int(u), pl, record=False)
                push(uid, {"title": title, "body": body[:180], "url": f"/radar?focus={item['lead']}",
                           "tag": f"radar-news-{story['id']}"})
            except Exception as exc:
                logger.debug("radar news push: %s", exc)
            try:
                import radar_alerts
                p0 = ((story.get("prices") or {}).get(item["lead"]) or {})
                radar_alerts.record(user_id=uid, kind="news", mode=None, symbol=item["lead"], price=p,
                                    at=now.timestamp(), title=title, session=(rows.get(item["lead"]) or {}).get("session"),
                                    news={"price": p0.get("price") if p0.get("at_publication") else None,
                                          "published_at": story.get("published_at"), "id": story["id"],
                                          "latency_s": (story.get("prices") or {}).get("_latency_s")},
                                    rvol=item.get("rvol"), spread_pct=item.get("spread_pct"), catalyst=a.get("label"),
                                    catalyst_score=a.get("score"), key=key)
            except Exception as exc:
                logger.debug("radar news log: %s", exc)
    return sent


def _on_news(story: dict) -> None:
    """A new story from the stream: alert at once, then AI review in the background (if enabled)."""
    import radar_news
    try:
        alert_news(story)
    except Exception as exc:
        logger.debug("radar news alert: %s", exc)
    radar_news.review_later(story)


def start_background() -> None:
    global _thread
    with _lock:
        if _thread and _thread.is_alive():
            return
        _thread = threading.Thread(target=loop, daemon=True, name="radar-scan")
        _thread.start()


# ── dilution / offering check (SEC filing index) ────────────────────────────

SHELF_FORMS = {"S-3", "S-3/A", "S-3ASR", "F-3", "F-3/A", "F-3ASR"}
REG_FORMS = {"S-1", "S-1/A", "F-1", "F-1/A"}
PROSPECTUS = re.compile(r"^424B[1-8]$")
_dilution_cache: dict[str, tuple[float, dict]] = {}
DILUTION_TTL = 6 * 3600


def dilution_from_submissions(submissions: dict, *, cik: str = "", today=None) -> dict:
    """Offering filings from SEC's filing index.

    424B prospectus in the last 30 days  -> "danger": an offering likely priced
    S-3 / F-3 shelf in the last 3 years   -> "watch": the company can sell shares
    S-1 / F-1 registration in 180 days    -> "watch": registering shares to sell
    Facts from the index only; the filing itself says what was sold."""
    from datetime import date as _date
    import filing_signals
    today = today or _date.today()
    rows = filing_signals._rows(((submissions or {}).get("filings") or {}).get("recent") or {})
    if not rows:
        return {"available": False, "level": None, "items": [], "reason": "no filing index"}
    items = []
    for r in rows:
        d = filing_signals._as_date(r["filed"])
        if not d or d > today:
            continue
        age = (today - d).days
        form = r["form"].upper()
        if PROSPECTUS.match(form) and age <= 30:
            kind, level, why = "prospectus", "danger", "Prospectus filed — an offering has likely priced"
        elif form in SHELF_FORMS and age <= 3 * 365:
            kind, level, why = "shelf", "watch", "Shelf registration — the company can sell new shares"
        elif form in REG_FORMS and age <= 180:
            kind, level, why = "registration", "watch", "Registration to sell shares"
        else:
            continue
        items.append({"form": r["form"], "filed": r["filed"], "days_ago": age, "kind": kind, "level": level,
                      "why": why, "url": filing_signals._filing_url(cik, r["accn"], r["doc"]) if cik else ""})
    items.sort(key=lambda x: x["filed"], reverse=True)
    level = "danger" if any(i["level"] == "danger" for i in items) else ("watch" if items else "clear")
    return {"available": True, "level": level, "items": items[:6]}


def dilution_for(sym: str) -> dict:
    """Never raises; cached 6 h per symbol."""
    hit = _dilution_cache.get(sym)
    if hit and time.time() - hit[0] < DILUTION_TTL:
        return hit[1]
    try:
        import fundamentals_engine as fe
        import filing_signals
        cik, _name = fe._edgar_cik(sym)
        if not cik:
            out = {"available": False, "level": None, "items": [], "reason": "not found at SEC"}
        else:
            resp = fe._req_module.get(filing_signals._SUBMISSIONS_URL.format(cik=cik), timeout=10,
                                      headers=fe._EDGAR_HEADERS)
            out = (dilution_from_submissions(resp.json(), cik=cik) if resp.status_code == 200
                   else {"available": False, "level": None, "items": [], "reason": f"SEC returned {resp.status_code}"})
    except Exception as exc:
        out = {"available": False, "level": None, "items": [], "reason": f"lookup failed ({type(exc).__name__})"}
    _dilution_cache[sym] = (time.time(), out)
    return out


def detail(sym: str, crit: dict, snap: dict | None = None) -> dict:
    """Everything the side panel shows for one symbol besides chart and depth."""
    snap = snapshot() if snap is None else snap
    halts = [h for h in (snap.get("halts") or []) if h.get("symbol") == sym]
    active = {h["symbol"] for h in halts if h.get("active")}
    row = next((r for r in snap.get("rows") or [] if r.get("symbol") == sym), None)
    if snap.get("backup") and row and time.time() - row["quote_epoch"] > RECENT_TRADE_SECONDS:
        row = None
    import radar_risk
    try:
        risk = radar_risk.assess(sym, row)
    except Exception as exc:
        logger.debug("radar risk %s: %s", sym, exc)
        risk = {"available": False, "partial": True, "dilution": "unknown", "level": "unknown", "items": [],
                "reason": f"risk check failed ({type(exc).__name__})"}
    return {"symbol": sym, "row": score(row, crit, active) if row else None, "halts": halts,
            "dilution": dilution_for(sym), "risk": risk}
