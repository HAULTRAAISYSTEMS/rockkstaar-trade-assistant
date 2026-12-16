"""Radar data quality: what each number is measured against, and how fresh it is.

Fixes the causes behind the Radar problems seen in December 2026:

* Unusually large relative volume. The old pace divided today's volume by the
  share of the regular session elapsed *by the clock*, on any day. On a
  Saturday morning the closed-market board divided Friday's full volume by
  5% and showed 20x. Now: on a non-trading day or after the session the last
  session is complete (fraction 1.0); during the session the fraction follows a
  typical intraday volume curve (heavy open and close) instead of a straight
  line; and where per-stock history is available, volume is compared with the
  same time of day over the last sessions (premarket included).
* Extremely high spreads. A closed-market or extended-hours quote has a wide or
  stale bid/ask. Each spread now carries its session, and only a regular-session
  spread from a fresh quote counts as a tradable spread.
* Missing free float. Float comes from Yahoo's float figure when it loads and,
  always, from the shares outstanding the company reports to the SEC. Float can
  never exceed shares outstanding, so outstanding under the limit proves the
  float pillar; outstanding over it leaves float unknown (never a pass).
* Data states. Every source records its last success and last failure, so the
  page can say live, delayed, stale, closed-market, missing or failed.
"""
from __future__ import annotations

import json
import logging
import threading
import time
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

logger = logging.getLogger(__name__)

ET = ZoneInfo("America/New_York")

# Share of a typical regular session's volume traded in each half hour,
# 9:30-16:00 (13 buckets; sums to 1). US equities trade most at the open and
# the close; a straight line overstates mid-morning and understates the close.
VOLUME_CURVE = (0.13, 0.085, 0.07, 0.06, 0.055, 0.05, 0.05, 0.05, 0.055, 0.06, 0.07, 0.09, 0.175)
CURVE_FLOOR = 0.05            # the first minutes would divide by ~0
PROFILE_SESSIONS = 10         # comparable sessions for same-time-of-day volume
PROFILE_MIN_SESSIONS = 3
PROFILE_STEP = 5              # minutes per profile point (5-minute bars)
DAY_START = 4 * 60            # 4:00 ET, extended hours open
DAY_END = 20 * 60             # 20:00 ET, extended hours close

SPREAD_WIDE = 3.0             # % : wider than this isn't a tradable spread
SPREAD_UNRELIABLE = 15.0      # % : a quote this wide is a broken or empty book
QUOTE_FRESH = 120             # seconds: an older quote's bid/ask isn't current

FLOAT_TTL = 24 * 3600
PROFILE_TTL = 6 * 3600


# ── sessions ────────────────────────────────────────────────────────────────

def session_of(now: datetime) -> dict:
    """{'session': pre_market|regular|after_hours|closed, 'trading_day': bool}."""
    from exchange_schedule import is_trading_day, session_status
    et = now.astimezone(ET)
    try:
        s = session_status(et)["session"]
    except Exception:
        s = "unknown"
    try:
        trading = bool(is_trading_day(et.date()))
    except Exception:
        trading = et.weekday() < 5
    if s == "unknown":
        m = et.hour * 60 + et.minute
        s = ("closed" if not trading or m < DAY_START or m >= DAY_END else
             "pre_market" if m < 570 else "regular" if m < 960 else "after_hours")
    return {"session": s, "trading_day": trading}


def curve_fraction(now: datetime) -> float | None:
    """Share of a typical session's volume done by `now`.

    None before the open on a trading day (premarket has no regular-session
    pace). 1.0 once the session is over and on days the market is closed —
    the volume on the quote is then the last complete session's.
    """
    info = session_of(now)
    et = now.astimezone(ET)
    m = et.hour * 60 + et.minute + et.second / 60
    if not info["trading_day"] or info["session"] in ("after_hours",):
        return 1.0
    if info["session"] == "closed":
        return 1.0 if m >= 570 else None if m >= DAY_START else 1.0
    if info["session"] == "pre_market" or m < 570:
        return None
    done, minutes = 0.0, m - 570
    for i, share in enumerate(VOLUME_CURVE):
        lo = i * 30
        if minutes >= lo + 30:
            done += share
        elif minutes > lo:
            done += share * (minutes - lo) / 30
    return max(CURVE_FLOOR, min(1.0, done))


# ── same-time-of-day volume profiles ────────────────────────────────────────

def build_profile(bars: dict | None, today: date) -> dict | None:
    """Average cumulative volume at each 5-minute mark (4:00-20:00 ET) over the
    last PROFILE_SESSIONS complete sessions before `today`, from 5-minute bars
    that include extended hours. None with fewer than PROFILE_MIN_SESSIONS."""
    ts, vols = (bars or {}).get("timestamps") or [], (bars or {}).get("volumes") or []
    if not ts or len(ts) != len(vols):
        return None
    points = (DAY_END - DAY_START) // PROFILE_STEP
    days: dict[date, list[float]] = {}
    for t, v in zip(ts, vols):
        et = datetime.fromtimestamp(t, timezone.utc).astimezone(ET)
        d = et.date()
        if d >= today:
            continue
        m = et.hour * 60 + et.minute
        if not DAY_START <= m < DAY_END:
            continue
        days.setdefault(d, [0.0] * points)[(m - DAY_START) // PROFILE_STEP] += float(v or 0)
    recent = sorted(days)[-PROFILE_SESSIONS:]
    if len(recent) < PROFILE_MIN_SESSIONS:
        return None
    cum = [0.0] * points
    for d in recent:
        run = 0.0
        for i, v in enumerate(days[d]):
            run += v
            cum[i] += run
    cum = [c / len(recent) for c in cum]
    if cum[-1] <= 0:
        return None
    return {"cum": cum, "sessions": len(recent), "through": recent[-1].isoformat(), "step": PROFILE_STEP}


def typical_by(profile: dict, now: datetime) -> float | None:
    """Typical cumulative volume by this time of day (end of day when closed)."""
    cum = profile.get("cum") or []
    if not cum:
        return None
    info = session_of(now)
    et = now.astimezone(ET)
    m = et.hour * 60 + et.minute + et.second / 60
    if not info["trading_day"] or m >= DAY_END:
        return cum[-1]
    if m < DAY_START:
        return cum[-1]          # overnight: the quote still carries the last session
    pos = (m - DAY_START) / profile.get("step", PROFILE_STEP)
    i = int(pos)
    if i >= len(cum) - 1:
        return cum[-1]
    lo = cum[i - 1] if i >= 1 else 0.0
    val = lo + (cum[i] - lo) * (pos - i)
    return val if val > 0 else None


def relative_volume(volume: float | None, avg10: float | None, now: datetime,
                    profile: dict | None = None) -> tuple[float | None, str]:
    """(rvol, basis). Same time of day when a profile is loaded; otherwise the
    10-day average day scaled by the typical intraday curve."""
    if not volume or volume <= 0:
        return (0.0 if volume == 0 and (avg10 or profile) else None), "no volume yet"
    if profile:
        typ = typical_by(profile, now)
        if typ and typ > 0:
            return round(volume / typ, 2), f"vs. the same time of day, last {profile['sessions']} sessions"
    if not avg10 or avg10 <= 0:
        return None, "no average volume"
    frac = curve_fraction(now)
    info = session_of(now)
    if frac is None:
        return round(volume / avg10, 2), "premarket vs. a whole average day (reads low)"
    basis = ("last complete session vs. 10-day average" if frac >= 1.0 and info["session"] in ("closed", "after_hours")
             else "paced to a typical intraday volume curve")
    return round(volume / (avg10 * frac), 2), basis


# ── spreads ─────────────────────────────────────────────────────────────────

def spread(bid, ask, *, session: str, quote_epoch: float | None, now: float | None = None) -> dict:
    """{'pct', 'state'} — state is one of:
       ok           regular session, fresh quote, within SPREAD_WIDE
       wide         regular session, fresh quote, wider than SPREAD_WIDE
       unreliable   wider than SPREAD_UNRELIABLE: an empty or broken book
       extended     premarket / after hours (spreads are naturally wider)
       closed       market closed: the last quote's bid/ask, not tradable now
       stale        quote older than QUOTE_FRESH seconds
       none         no two-sided quote
    Only 'ok' and 'wide' are current regular-session spreads."""
    now = now or time.time()
    try:
        b, a = float(bid or 0), float(ask or 0)
    except (TypeError, ValueError):
        b = a = 0.0
    if b <= 0 or a <= 0 or a < b:
        return {"pct": None, "state": "none"}
    pct = round((a - b) / ((a + b) / 2) * 100, 2)
    if session == "closed":
        state = "closed"
    elif quote_epoch and now - quote_epoch > QUOTE_FRESH:
        state = "stale"
    elif pct > SPREAD_UNRELIABLE:
        state = "unreliable"
    elif session in ("pre_market", "after_hours"):
        state = "extended"
    else:
        state = "wide" if pct > SPREAD_WIDE else "ok"
    return {"pct": pct, "state": state}


# ── float ───────────────────────────────────────────────────────────────────

_float_cache: dict[str, tuple[float, dict]] = {}
_profile_cache: dict[str, tuple[float, str, dict | None]] = {}
_cache_lock = threading.Lock()


def _yahoo_float(sym: str) -> float | None:
    try:
        import yfinance as yf
        info = yf.Ticker(sym).get_info() or {}
        v = info.get("floatShares")
        return float(v) if v and float(v) > 0 else None
    except Exception as exc:
        logger.debug("yahoo float %s: %s", sym, exc)
        return None


def _sec_outstanding(sym: str) -> tuple[float | None, str | None, str | None]:
    """Latest dei:EntityCommonStockSharesOutstanding (cover page), summed over
    share classes reported on the same date. (shares, as_of, url)."""
    try:
        import fundamentals_engine as fe
        cik, _name = fe._edgar_cik(sym)
        if not cik:
            return None, None, None
        url = (f"https://data.sec.gov/api/xbrl/companyconcept/CIK{int(cik):010d}"
               f"/dei/EntityCommonStockSharesOutstanding.json")
        resp = fe._req_module.get(url, timeout=10, headers=fe._EDGAR_HEADERS)
        if resp.status_code != 200:
            return None, None, None
        facts = ((resp.json() or {}).get("units") or {}).get("shares") or []
        return outstanding_from_facts(facts) + (url,)
    except Exception as exc:
        logger.debug("sec outstanding %s: %s", sym, exc)
        return None, None, None


def outstanding_from_facts(facts: list[dict]) -> tuple[float | None, str | None]:
    """Newest filing's cover-page count; classes reported for the same date are summed."""
    rows = [f for f in facts or [] if f.get("val") and f.get("end") and f.get("filed")]
    if not rows:
        return None, None
    newest = max(rows, key=lambda f: (f["filed"], f["end"]))
    same = [f for f in rows if f.get("accn") == newest.get("accn") and f["end"] == newest["end"]]
    total = sum(float(f["val"]) for f in same) if same else float(newest["val"])
    return (total if total > 0 else None), newest["end"]


def float_for(sym: str, *, yahoo=None, sec=None) -> dict:
    """{'float', 'outstanding', 'source', 'as_of', 'url'} — never raises. Cached 24 h."""
    with _cache_lock:
        hit = _float_cache.get(sym)
    if hit and time.time() - hit[0] < FLOAT_TTL:
        return hit[1]
    yahoo = yahoo or _yahoo_float
    sec = sec or _sec_outstanding
    out_shares, as_of, url = sec(sym)
    fl = yahoo(sym)
    if fl and out_shares and fl > out_shares * 1.05:
        fl = None           # a float above shares outstanding is a bad figure
    out = {"float": fl, "outstanding": out_shares, "as_of": as_of, "url": url,
           "source": ("Yahoo Finance float" if fl else None),
           "outstanding_source": ("SEC cover page (shares outstanding)" if out_shares else None),
           "checked_at": time.time()}
    with _cache_lock:
        _float_cache[sym] = (time.time(), out)
    return out


def float_pillar(info: dict | None, max_m: float) -> dict:
    """{'state': pass|fail|nodata, 'shares', 'basis'}. Unknown never passes."""
    info = info or {}
    fl, outs = info.get("float"), info.get("outstanding")
    limit = max_m * 1e6
    if fl:
        return {"state": "pass" if fl < limit else "fail", "shares": fl, "basis": "float"}
    if outs and outs < limit:
        return {"state": "pass", "shares": outs, "basis": "outstanding"}
    if outs:
        return {"state": "nodata", "shares": outs, "basis": "outstanding_over"}
    return {"state": "nodata", "shares": None, "basis": "unknown"}


def profile_for(sym: str, now: datetime, *, fetch=None) -> dict | None:
    """Same-time-of-day volume profile, built once per day per symbol."""
    today = now.astimezone(ET).date().isoformat()
    with _cache_lock:
        hit = _profile_cache.get(sym)
    if hit and hit[1] == today and time.time() - hit[0] < PROFILE_TTL:
        return hit[2]
    if fetch is None:
        def fetch(s):
            import market_data
            data, _meta = market_data._alpaca_bars(s, "5m", "1mo", True)
            return data
    try:
        prof = build_profile(fetch(sym), now.astimezone(ET).date())
    except Exception as exc:
        logger.debug("volume profile %s: %s", sym, exc)
        prof = None
    with _cache_lock:
        _profile_cache[sym] = (time.time(), today, prof)
    return prof


def cached_profile(sym: str, now: datetime) -> dict | None:
    today = now.astimezone(ET).date().isoformat()
    with _cache_lock:
        hit = _profile_cache.get(sym)
    return hit[2] if hit and hit[1] == today else None


def cached_float(sym: str) -> dict | None:
    with _cache_lock:
        hit = _float_cache.get(sym)
    return hit[1] if hit and time.time() - hit[0] < FLOAT_TTL else None


# ── source health ───────────────────────────────────────────────────────────

SOURCES = {
    # key: (label, live-within seconds, stale-after seconds, delayed by nature)
    "quotes": ("Schwab quotes", 30, 300, False),
    "stream": ("Schwab live stream", 10, 60, False),
    "halts": ("Nasdaq halts feed", 60, 300, False),
    "news_stream": ("Benzinga news stream (Alpaca)", 120, 900, False),
    "news_lookup": ("Ticker news lookups", 600, 3600, False),
    "float": ("Float & shares outstanding", 6 * 3600, 48 * 3600, True),
    "profile": ("Same-time-of-day volume (Alpaca bars)", 6 * 3600, 48 * 3600, True),
    "sec": ("SEC filings", 6 * 3600, 48 * 3600, True),
}


class Health:
    """Last success / failure per source. Kept by the scanner, written into the snapshot."""

    def __init__(self, clock=time.time):
        self.clock = clock
        self.data: dict[str, dict] = {}

    def ok(self, key: str, note: str = "") -> None:
        d = self.data.setdefault(key, {})
        d["last_ok"] = self.clock()
        d["note"] = note

    def fail(self, key: str, error: str) -> None:
        d = self.data.setdefault(key, {})
        d["last_error"] = self.clock()
        d["error"] = str(error)[:160]

    def dump(self) -> dict:
        return json.loads(json.dumps(self.data))


def source_states(health: dict | None, *, session: str, now: float | None = None,
                  configured: dict | None = None) -> list[dict]:
    """One row per source: state in live | delayed | stale | closed | missing | failed | off."""
    now = now or time.time()
    health = health or {}
    configured = configured or {}
    out = []
    for key, (label, live_s, stale_s, delayed) in SOURCES.items():
        h = health.get(key) or {}
        ok_at, err_at = h.get("last_ok"), h.get("last_error")
        if configured.get(key) is False:
            state = "off"
        elif err_at and (not ok_at or err_at > ok_at):
            state = "failed"
        elif not ok_at:
            state = "missing"
        elif session == "closed" and key in ("quotes", "stream", "halts"):
            state = "closed"
        else:
            age = now - ok_at
            state = ("stale" if age > stale_s else "delayed" if delayed or age > live_s else "live")
        out.append({"key": key, "label": label, "state": state,
                    "last_ok": ok_at, "last_error": err_at, "error": h.get("error") if state == "failed" else None,
                    "note": h.get("note") or ""})
    return out


def board_state(snap: dict, *, session: str, now: float | None = None) -> dict:
    """What the whole board is: live, delayed, stale, closed-market, missing or failed."""
    now = now or time.time()
    full_at, hot_at = snap.get("full_at"), snap.get("hot_at")
    if snap.get("backup") and snap.get("quoted_count"):
        if now - (snap.get("written_at") or 0) > 120:
            return {"state": "stale", "as_of": snap.get("written_at"), "text": "Backup quotes stale"}
        return {"state": "delayed", "as_of": snap["written_at"], "text": "Price only · limited coverage"}
    if not full_at:
        return {"state": "failed" if snap.get("status") not in (None, "starting", "waiting for the first scan")
                and "unavailable" in str(snap.get("status")) else "missing",
                "as_of": None, "text": snap.get("status") or "Waiting for the first scan"}
    as_of = max(full_at, hot_at or 0)
    age = now - as_of
    when = datetime.fromtimestamp(as_of, ET)
    stamp = when.strftime("%a %b %-d, %-I:%M %p ET")
    if session == "closed":
        return {"state": "closed", "as_of": as_of, "text": f"Market closed · last quotes {stamp}"}
    if age > 600:
        return {"state": "stale", "as_of": as_of, "text": f"Stale · last update {stamp}"}
    if age > 60:
        return {"state": "delayed", "as_of": as_of, "text": f"Delayed · {int(age)}s old"}
    return {"state": "live", "as_of": as_of, "text": "Live"}
