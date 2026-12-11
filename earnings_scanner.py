"""Earnings scanner: detect a watched company's results the minute they are out.

WHY THIS EXISTS. Results used to reach the notification center two ways, and
both could miss a report entirely:

  * the earnings calendar's "actual EPS" — but the primary calendar source
    (Yahoo) carries dates, not actuals, and Finnhub (which has actuals) was
    only asked about tickers Yahoo had missed; the calendar is cached for six
    hours and drops a company the day after it reports;
  * the 8-K press-release reader — which only reported a release filed AFTER
    the company's latest 10-Q. Marvell filed its Q3 FY2027 10-Q on December 1,
    2026, the same day as the release, so its results were never shown.

WHAT THIS DOES. For every ticker on a watchlist:

  1. Keeps the schedule (date, session, consensus EPS and revenue) in its own
     table, so the estimates are still there after the calendar forgets the
     row, and the scan knows when to look hard.
  2. Around a scheduled release (before the open 06:00-10:30 ET, after the
     close 15:50-20:30 ET and the next morning, all day when the time is not
     announced) it checks every 60-120 seconds. Near the date it checks every
     15 minutes; every 30 minutes it sweeps every watched company for the last
     ten days (backfill).
  3. Sources, in order, each with retries and a circuit breaker:
        SEC EDGAR 8-K Item 2.02, exhibit 99.1   (official, verified)
        the company's investor-relations RSS     (official, verified)
        Finnhub, then FMP earnings endpoints     (provider, unverified)
     The 10-Q is never waited for and never required.
  4. Reads revenue, net income, GAAP and adjusted diluted EPS, year-over-year
     growth and guidance (earnings_parse), labels the fiscal quarter correctly
     for companies whose fiscal year is not the calendar year, and compares
     with the consensus only when the accounting bases match.
  5. Notifies each follower once — in-app always, browser push unless they
     are in quiet hours — keyed on (ticker, fiscal period), so two sources, two
     workers, the cron and a retry all produce one notification.

Health (last tick, last success and last error per source, consecutive
failures, calls today) and an error log are kept for the admin page.
"""
from __future__ import annotations

import json
import logging
import math
import re
import threading
import time
import uuid
from datetime import date, datetime, timedelta, timezone
from urllib.parse import urlsplit
from xml.etree import ElementTree as ET
from zoneinfo import ZoneInfo

import earnings_parse as ep

logger = logging.getLogger(__name__)
ET_ZONE = ZoneInfo("America/New_York")

TICK_SECONDS = 60
HOT_EVERY = {"BMO": 60, "AMC": 60, "DMH": 90, "TBD": 120}
NEAR_EVERY = 15 * 60
SWEEP_EVERY = 30 * 60
EVENTS_EVERY = 15 * 60
PROVIDER_GRACE = 25 * 60        # wait this long after a window opens before trusting a provider alone
PROVIDER_EVERY = 10 * 60
BACKFILL_DAYS = 10
PUSH_FRESH = timedelta(hours=24)  # older results are caught up in-app only
EPS_TOL = 0.005                 # same cent
REV_TOL = 0.005                 # within 0.5% of the estimate
FMP_DAILY_CAP = 40              # FMP free plan: 250 calls a day shared with the app
BREAKER_FAILS, BREAKER_COOL = 5, 10 * 60
LOG_KEEP = 800
SEC_GAP = 0.15                  # SEC asks for at most 10 requests a second

# Official investor-relations RSS feeds. Add more on the admin page.
SEED_IR_FEEDS = {
    "MRVL": "https://investor.marvell.com/rss-news-feed",
    "COST": "https://investor.costco.com/rss/PressRelease.aspx",
}

SEC_HEADERS = {"User-Agent": "HAULTRA-AI/1.0 contact@haultra.ai", "Accept-Encoding": "gzip, deflate"}
SOURCES = ("calendar", "sec", "ir", "finnhub", "fmp")
SOURCE_LABEL = {"sec": "SEC 8-K", "ir": "company press release", "finnhub": "Finnhub", "fmp": "FMP"}


# ── storage ────────────────────────────────────────────────────────────────
def ensure_tables(conn) -> None:
    from database import ensure_schema
    ensure_schema(conn, "earnings_scanner",
                  ["earnings_events", "earnings_results", "earnings_scan_log", "earnings_ir_feeds"], _create)


def _create(conn) -> None:
    conn.execute("""CREATE TABLE IF NOT EXISTS earnings_events (
        id TEXT PRIMARY KEY, ticker TEXT NOT NULL, event_date TEXT NOT NULL, session TEXT,
        fiscal_quarter INTEGER, fiscal_year INTEGER, eps_est REAL, rev_est REAL, source TEXT,
        updated_at TEXT NOT NULL)""")
    conn.execute("""CREATE TABLE IF NOT EXISTS earnings_results (
        id TEXT PRIMARY KEY, ticker TEXT NOT NULL, period_key TEXT NOT NULL, fiscal_label TEXT,
        period_end TEXT, event_date TEXT, filed TEXT, detected_at TEXT NOT NULL, source TEXT NOT NULL,
        verified INTEGER NOT NULL DEFAULT 0, accn TEXT, url TEXT, data TEXT NOT NULL, notified_at TEXT)""")
    conn.execute("""CREATE TABLE IF NOT EXISTS earnings_scan_log (
        id TEXT PRIMARY KEY, at TEXT NOT NULL, level TEXT NOT NULL, source TEXT, ticker TEXT, message TEXT)""")
    conn.execute("""CREATE TABLE IF NOT EXISTS earnings_ir_feeds (
        ticker TEXT PRIMARY KEY, url TEXT NOT NULL, added_at TEXT NOT NULL)""")


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _get_conn(conn=None):
    if conn is not None:
        return conn, False
    from database import get_db
    return get_db(), True


def log(conn, level: str, message: str, *, source: str = "", ticker: str = "", now: datetime | None = None) -> None:
    try:
        conn.execute("INSERT INTO earnings_scan_log (id, at, level, source, ticker, message) VALUES (?,?,?,?,?,?)",
                     (uuid.uuid4().hex, (now or _now()).isoformat(timespec="seconds"), level, source,
                      ticker, str(message)[:500]))
        conn.commit()
    except Exception as exc:
        logger.debug("earnings scan log: %s", exc)


def _prune_log(conn) -> None:
    try:
        rows = conn.execute("SELECT at FROM earnings_scan_log ORDER BY at DESC LIMIT 1 OFFSET ?", (LOG_KEEP,)).fetchall()
        if rows:
            conn.execute("DELETE FROM earnings_scan_log WHERE at < ?", (rows[0]["at"],))
            conn.commit()
    except Exception:
        pass


# ── health ─────────────────────────────────────────────────────────────────
HEALTH_KEY = "earnings_scanner_health"


class Health:
    """Per-source success / failure counts, persisted once per tick."""

    def __init__(self, data: dict | None = None):
        self.data = data if isinstance(data, dict) else {}
        self.data.setdefault("sources", {})

    @classmethod
    def load(cls, get=None):
        try:
            if get is None:
                from database import get_setting as get
            return cls(json.loads(get(HEALTH_KEY) or "{}"))
        except Exception:
            return cls()

    def save(self, put=None) -> None:
        try:
            if put is None:
                from database import set_setting as put
            put(HEALTH_KEY, json.dumps(self.data, default=str))
        except Exception as exc:
            logger.debug("earnings health save: %s", exc)

    def src(self, name: str) -> dict:
        return self.data["sources"].setdefault(name, {"ok": 0, "fail": 0, "fails_in_row": 0})

    def ok(self, name: str, now: datetime) -> None:
        s = self.src(name)
        s["ok"] += 1
        s["fails_in_row"] = 0
        s["last_ok"] = now.isoformat(timespec="seconds")
        self._count(s, now)

    def fail(self, name: str, now: datetime, error: str) -> None:
        s = self.src(name)
        s["fail"] += 1
        s["fails_in_row"] = s.get("fails_in_row", 0) + 1
        s["last_error"] = str(error)[:200]
        s["last_error_at"] = now.isoformat(timespec="seconds")
        self._count(s, now)

    def _count(self, s: dict, now: datetime) -> None:
        day = now.astimezone(ET_ZONE).date().isoformat()
        if s.get("day") != day:
            s["day"], s["calls_today"] = day, 0
        s["calls_today"] = s.get("calls_today", 0) + 1

    def calls_today(self, name: str, now: datetime) -> int:
        s = self.src(name)
        return s.get("calls_today", 0) if s.get("day") == now.astimezone(ET_ZONE).date().isoformat() else 0

    def open(self, name: str, now: datetime) -> bool:
        """Circuit breaker: after repeated failures, rest the source for a while."""
        s = self.src(name)
        if s.get("fails_in_row", 0) < BREAKER_FAILS or not s.get("last_error_at"):
            return True
        try:
            last = datetime.fromisoformat(s["last_error_at"])
        except ValueError:
            return True
        return (now - last).total_seconds() >= BREAKER_COOL


# ── HTTP with retries ──────────────────────────────────────────────────────
class Fetcher:
    """GET with retries (timeouts, 429 and 5xx), backoff and per-host pacing.
    `get` is requests.get or a stand-in; `sleep` is injectable for tests."""

    RETRY_STATUS = {429, 500, 502, 503, 504}

    def __init__(self, health: Health, get=None, sleep=time.sleep, attempts: int = 3, now=_now):
        if get is None:
            import requests
            get = requests.get
        self.health, self._get, self.sleep, self.attempts, self.now = health, get, sleep, attempts, now
        self._last_sec = 0.0

    def get(self, source: str, url: str, *, params=None, headers=None, timeout: float = 10):
        if not self.health.open(source, self.now()):
            raise RuntimeError(f"{source} paused after repeated failures")
        last_exc = None
        for attempt in range(self.attempts):
            if source == "sec":
                wait = SEC_GAP - (time.monotonic() - self._last_sec)
                if wait > 0:
                    self.sleep(wait)
                self._last_sec = time.monotonic()
            try:
                resp = self._get(url, params=params, headers=headers, timeout=timeout)
                status = getattr(resp, "status_code", 200)
                if status in self.RETRY_STATUS:
                    last_exc = RuntimeError(f"HTTP {status}")
                elif status >= 400:
                    self.health.fail(source, self.now(), f"HTTP {status}")
                    return None
                else:
                    self.health.ok(source, self.now())
                    return resp
            except Exception as exc:
                last_exc = exc
            if attempt < self.attempts - 1:
                self.sleep((0.5, 2.0, 5.0)[min(attempt, 2)])
        self.health.fail(source, self.now(), f"{type(last_exc).__name__}: {last_exc}")
        raise RuntimeError(f"{source}: {last_exc}")


# ── fiscal periods and keys ────────────────────────────────────────────────
def period_key(ticker: str, period_end: str | None, event_date: str | None) -> str:
    month = ep.period_month(period_end)
    return f"{ticker.upper()}|{month}" if month else f"{ticker.upper()}|EV{event_date or 'unknown'}"


def fiscal_label(res: dict) -> str | None:
    q, y = res.get("fiscal_quarter"), res.get("fiscal_year")
    return f"Q{q} FY{y}" if q and y else None


# ── schedule ───────────────────────────────────────────────────────────────
def _session(row: dict) -> str:
    raw = str(row.get("time_label") or row.get("time_code") or "").upper()
    return {"BMO": "BMO", "AMC": "AMC", "DMH": "DMH"}.get(raw, "TBD")


def store_events(conn, rows: list[dict], watch: set[str], now: datetime) -> int:
    """Upsert the watched part of the calendar. A later calendar row never
    erases an estimate with a blank."""
    n = 0
    for r in rows:
        t = str(r.get("ticker") or "").upper()
        day = str(r.get("date") or "")[:10]
        if t not in watch or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", day):
            continue
        rid = f"{t}|{day}"
        old = conn.execute("SELECT * FROM earnings_events WHERE id = ?", (rid,)).fetchone()
        old = dict(old) if old else {}

        def pick(new, key):
            return new if new is not None else old.get(key)
        eps, revenue = _num(r.get("eps_est")), _num(r.get("rev_est"))
        eps_basis = _eps_basis(r.get("eps_est_basis"))
        revenue_basis = _revenue_basis(r.get("rev_est_basis"))
        vals = (t, day, _session(r) if _session(r) != "TBD" or not old else old.get("session") or "TBD",
                pick(r.get("fiscal_quarter"), "fiscal_quarter"), pick(r.get("fiscal_year"), "fiscal_year"),
                pick(eps, "eps_est"), pick(revenue, "rev_est"),
                r.get("source") or old.get("source") or "calendar", now.isoformat(timespec="seconds"),
                eps_basis if eps is not None else old.get("eps_est_basis"),
                revenue_basis if revenue is not None else old.get("rev_est_basis"))
        if old:
            conn.execute("UPDATE earnings_events SET ticker=?, event_date=?, session=?, fiscal_quarter=?, fiscal_year=?, "
                         "eps_est=?, rev_est=?, source=?, updated_at=?, eps_est_basis=?, rev_est_basis=? WHERE id=?", (*vals, rid))
        else:
            conn.execute("INSERT INTO earnings_events (ticker, event_date, session, fiscal_quarter, fiscal_year, "
                         "eps_est, rev_est, source, updated_at, eps_est_basis, rev_est_basis, id) "
                         "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)", (*vals, rid))
        n += 1
    conn.commit()
    return n


def _num(v):
    try:
        x = float(v)
        return x if math.isfinite(x) else None
    except (TypeError, ValueError):
        return None


def _calendar_rows(cal: dict) -> list[dict]:
    rows = []
    for bucket in ("today", "tomorrow", "this_week", "coming_up", "recent"):
        rows += [r for r in (cal or {}).get(bucket) or [] if isinstance(r, dict)]
    return rows


def windows(event_date: str, session: str) -> list[tuple[datetime, datetime]]:
    """When a release can land, in ET."""
    d = date.fromisoformat(event_date)

    def at(day, h, m):
        return datetime(day.year, day.month, day.day, h, m, tzinfo=ET_ZONE)
    nxt = d + timedelta(days=1)
    if session == "BMO":
        return [(at(d, 6, 0), at(d, 10, 30))]
    if session == "AMC":
        return [(at(d, 15, 50), at(d, 20, 30)), (at(nxt, 6, 0), at(nxt, 9, 30))]
    if session == "DMH":
        return [(at(d, 9, 0), at(d, 17, 0))]
    return [(at(d, 6, 0), at(d, 20, 30)), (at(nxt, 6, 0), at(nxt, 9, 30))]


def poll_interval(ev: dict, now: datetime) -> int | None:
    """Seconds between checks for this event right now, or None to leave it to the sweep."""
    try:
        d = date.fromisoformat(ev["event_date"])
    except (KeyError, ValueError):
        return None
    now_et = now.astimezone(ET_ZONE)
    session = ev.get("session") or "TBD"
    for a, b in windows(ev["event_date"], session):
        if a <= now_et <= b:
            return HOT_EVERY.get(session, 120)
    if -1 <= (now_et.date() - d).days <= 3:
        return NEAR_EVERY
    return None


def window_opened(ev: dict, now: datetime) -> datetime | None:
    first = windows(ev["event_date"], ev.get("session") or "TBD")[0][0]
    return first if now.astimezone(ET_ZONE) >= first else None


# ── sources ────────────────────────────────────────────────────────────────
_RESULT_TITLE = re.compile(r"(report|announce|post|deliver)s?.{0,80}(quarter|fiscal|results)|financial results|"
                           r"(first|second|third|fourth)[- ]quarter.{0,40}results", re.I)


def _cik(ticker: str):
    import fundamentals_engine as fe
    cik, _ = fe._edgar_cik(ticker)
    return cik


# Filings and feed items already read and found not to be results (a
# conference-call notice, a preliminary revenue update): not fetched again.
_NOT_RESULTS: set[str] = set()


def from_sec(ticker: str, since: str, fetch: Fetcher, *, seen_accns: set, cik_lookup=_cik) -> list[dict]:
    """Earnings releases (8-K Item 2.02) filed on or after `since`, read from
    exhibit 99.1. Does not look at 10-Q timing at all."""
    import earnings_release as er
    cik = cik_lookup(ticker)
    if not cik:
        return []
    sub = fetch.get("sec", f"https://data.sec.gov/submissions/CIK{int(cik):010d}.json", headers={**SEC_HEADERS, "Host": "data.sec.gov"})
    if sub is None:
        return []
    data = sub.json()
    fye = str(data.get("fiscalYearEnd") or "") or None
    recent = (data.get("filings") or {}).get("recent") or {}
    forms, days = recent.get("form") or [], recent.get("filingDate") or []
    accns, items = recent.get("accessionNumber") or [], recent.get("items") or []
    accepted = recent.get("acceptanceDateTime") or []
    out = []
    for i in range(min(len(forms), len(days), len(accns))):
        form, day = str(forms[i]).strip(), str(days[i])[:10]
        if form not in ("8-K", "8-K/A") or day < since or "2.02" not in str(items[i] if i < len(items) else ""):
            continue
        accn = accns[i]
        if accn in seen_accns or accn in _NOT_RESULTS:
            continue
        folder = f"https://www.sec.gov/Archives/edgar/data/{int(cik)}/{accn.replace('-', '')}"
        idx = fetch.get("sec", folder + "/index.json", headers=SEC_HEADERS)
        name = er._exhibit_name(idx.json()) if idx is not None else None
        if not name:
            out.append({"accn": accn, "filed": day, "unreadable": True, "url": f"{folder}/{accn}-index.html"})
            continue
        doc = fetch.get("sec", f"{folder}/{name}", headers=SEC_HEADERS, timeout=20)
        if doc is None:
            continue
        parsed = ep.parse(doc.text)
        out.append({**parsed, "accn": accn, "filed": day, "accepted": str(accepted[i]) if i < len(accepted) else None,
                    "url": f"{folder}/{name}", "source": "sec", "verified": bool(parsed.get("is_results")),
                    "fye": fye, "amended": form == "8-K/A", "release_parse_version": ep.RELEASE_PARSE_VERSION})
    return out


def from_ir(ticker: str, feed_url: str, since: str, fetch: Fetcher, *, seen_urls: set) -> list[dict]:
    """The company's own press release from its investor-relations RSS feed."""
    resp = fetch.get("ir", feed_url, headers={"User-Agent": "Mozilla/5.0 Tradestaar earnings scanner"})
    if resp is None:
        return []
    try:
        root = ET.fromstring(resp.content if hasattr(resp, "content") else resp.text.encode())
    except ET.ParseError as exc:
        raise RuntimeError(f"ir feed unreadable: {exc}") from None
    out = []
    for item in root.iter():
        if item.tag.split("}")[-1] not in ("item", "entry"):
            continue
        get = {c.tag.split("}")[-1]: (c.text or c.attrib.get("href") or "").strip() for c in item}
        title, link = get.get("title", ""), get.get("link", "")
        published = _rss_day(get.get("pubDate") or get.get("published"))
        day = published or _rss_day(get.get("updated"))
        if not link or link in seen_urls or link in _NOT_RESULTS or not _RESULT_TITLE.search(title):
            continue
        if day and day < since:
            continue
        page = fetch.get("ir", link, headers={"User-Agent": "Mozilla/5.0 Tradestaar earnings scanner"}, timeout=20)
        if page is None:
            continue
        parsed = ep.parse(page.text)
        if not parsed.get("is_results"):
            _NOT_RESULTS.add(link)
            continue
        if published:
            parsed.setdefault("public_release_date", published)
        out.append({**parsed, "filed": day or None, "url": link, "source": "ir", "verified": True, "title": title,
                    "release_parse_version": ep.RELEASE_PARSE_VERSION})
    return out


def _rss_day(raw: str) -> str | None:
    if not raw:
        return None
    try:
        from email.utils import parsedate_to_datetime
        return parsedate_to_datetime(raw).astimezone(ET_ZONE).date().isoformat()
    except (TypeError, ValueError, IndexError):
        pass
    m = re.match(r"(\d{4}-\d{2}-\d{2})", raw)
    return m.group(1) if m else None


def from_finnhub(ticker: str, fetch: Fetcher, key: str | None) -> list[dict]:
    """Finnhub's earnings surprises: actual and estimate EPS per quarter."""
    if not key:
        return []
    resp = fetch.get("finnhub", "https://finnhub.io/api/v1/stock/earnings", params={"symbol": ticker, "limit": 4, "token": key})
    if resp is None:
        return []
    rows = resp.json() if isinstance(resp.json(), list) else []
    out = []
    for r in rows:
        if r.get("actual") is None or not r.get("period"):
            continue
        q, y = r.get("quarter"), r.get("year")          # Finnhub reports the fiscal quarter and year
        out.append({"period_end": str(r["period"])[:10], "eps_provider": _num(r.get("actual")),
                    "fiscal_quarter": int(q) if q else None, "fiscal_year": int(y) if y else None,
                    "eps_est_provider": _num(r.get("estimate")), "source": "finnhub", "verified": False,
                    "is_results": True})
    return out


def from_fmp(ticker: str, fetch: Fetcher, key: str | None, health: Health, now: datetime) -> list[dict]:
    if not key or health.calls_today("fmp", now) >= FMP_DAILY_CAP:
        return []
    resp = fetch.get("fmp", "https://financialmodelingprep.com/stable/earnings", params={"symbol": ticker, "limit": 4, "apikey": key})
    if resp is None:
        return []
    payload = resp.json()
    if not isinstance(payload, list):
        raise RuntimeError(f"fmp: {str(payload)[:120]}")
    out = []
    for r in payload:
        if r.get("epsActual") is None and r.get("revenueActual") is None:
            continue
        out.append({"event_date": str(r.get("date") or "")[:10], "eps_provider": _num(r.get("epsActual")),
                    "eps_est_provider": _num(r.get("epsEstimated")), "revenue": _num(r.get("revenueActual")),
                    "rev_est_provider": _num(r.get("revenueEstimated")), "source": "fmp", "verified": False,
                    "is_results": True})
    return out


# ── comparison ─────────────────────────────────────────────────────────────
def verdict(actual, est, kind: str) -> str | None:
    if actual is None or est is None:
        return None
    if kind == "eps":
        diff = round(actual - est, 4)
        if abs(diff) <= EPS_TOL:
            return "MEET"
        return "BEAT" if diff > 0 else "MISS"
    if not est:
        return None
    rel = (actual - est) / abs(est)
    if abs(rel) <= REV_TOL:
        return "MEET"
    return "BEAT" if rel > 0 else "MISS"


def _eps_basis(value):
    if not isinstance(value, str):
        return None
    value = value.strip().casefold().replace("_", " ")
    if value in {"gaap", "gaap diluted", "gaap diluted eps", "reported diluted eps"}:
        return "gaap"
    if value in {"adjusted", "non-gaap", "non gaap", "adjusted diluted eps"}:
        return "adjusted"
    return None


def _revenue_basis(value):
    if not isinstance(value, str):
        return None
    value = value.strip().casefold().replace("_", " ")
    if value in {"total revenue", "consolidated revenue", "revenue"}:
        return "total_revenue"
    if value in {"net sales", "sales"}:
        return "net_sales"
    return "unknown" if value else None


def compare(res: dict, ev: dict | None) -> dict:
    """A published EPS number can be displayed without a compatible consensus."""
    ev = ev or {}
    eps_est, rev_est = _num(ev.get("eps_est")), _num(ev.get("rev_est"))
    eps_est_basis = _eps_basis(ev.get("eps_est_basis"))
    rev_est_basis = _revenue_basis(ev.get("rev_est_basis"))
    issues = res.get("validation_issues") or {}
    mismatch = any(res.get(k) and ev.get(k) and res[k] != ev[k] for k in ("fiscal_quarter", "fiscal_year", "currency"))
    eps = {basis: _num(res.get(key)) for basis, key in (("gaap", "eps_gaap"), ("adjusted", "eps_adj")) if key not in issues}
    eps_basis = next((b for b in (eps_est_basis, "adjusted", "gaap") if eps.get(b) is not None), None)
    eps_actual = eps.get(eps_basis)
    eps_pair = not mismatch and eps_basis is not None and eps_basis == eps_est_basis and eps_est is not None
    revenue = _num(res.get("revenue"))
    revenue_basis = _revenue_basis(res.get("revenue_basis"))
    rev_pair = (not mismatch and "revenue" not in issues and revenue is not None and revenue >= 0
                and rev_est is not None and rev_est > 0 and revenue_basis in {"total_revenue", "net_sales"}
                and revenue_basis == (rev_est_basis or "total_revenue"))
    # A provider-only row may compare the actual and estimate published together
    # for that quarter by the same provider. Never mix it with a calendar value.
    if res.get("source") in {"finnhub", "fmp"} and not res.get("verified"):
        eps_actual, eps_est = _num(res.get("eps_provider")), _num(res.get("eps_est_provider"))
        eps_basis = "provider" if eps_actual is not None else None
        eps_est_basis = None
        eps_pair = eps_actual is not None and eps_est is not None
        rev_est = _num(res.get("rev_est_provider"))
        rev_pair = revenue is not None and revenue >= 0 and rev_est is not None and rev_est > 0
    eps_diff = eps_actual - eps_est if eps_pair else None
    rev_diff = (revenue - rev_est) / rev_est if rev_pair else None
    out = {"eps_basis": eps_basis, "eps_actual": eps_actual, "eps_est": eps_est if eps_pair else None,
           "rev_est": rev_est if rev_pair else None, "eps_consensus": eps_est, "rev_consensus": rev_est,
           "eps_est_basis": eps_est_basis, "rev_est_basis": rev_est_basis,
           "eps_verdict": verdict(eps_actual, eps_est, "eps") if eps_pair else None,
           "rev_verdict": verdict(revenue, rev_est, "rev") if rev_pair else None,
           "eps_surprise": eps_diff, "rev_surprise": rev_diff,
           "eps_surprise_pct": 100 * eps_diff / abs(eps_est) if eps_diff is not None and eps_est else None,
           "rev_surprise_pct": 100 * rev_diff if rev_diff is not None else None}
    out["headline"] = out["eps_verdict"] or out["rev_verdict"]
    return out


# ── notification text ──────────────────────────────────────────────────────
def _money(v) -> str:
    if v is None:
        return "—"
    sign, a = ("-" if v < 0 else ""), abs(v)
    if a >= 1e9:
        return f"{sign}${a / 1e9 + 1e-9:,.2f}B"           # half-up: $4.095B shows as $4.10B
    if a >= 1e6:
        return f"{sign}${a / 1e6 + 1e-9:,.1f}M"
    return f"{sign}${a:,.0f}"


def _eps(v) -> str:
    return "—" if v is None else f"{'-' if v < 0 else ''}${abs(v):.2f}"


def _pct(v) -> str:
    return "" if v is None else f" ({'+' if v >= 0 else ''}{v * 100:.0f}% y/y)"


def _guide_line(g: list[dict]) -> str:
    parts = []
    for item in g[:3]:
        lo, hi, mid = item.get("low"), item.get("high"), item.get("mid")
        fmt = _money if item["metric"] == "revenue" else _eps
        val = f"{fmt(lo)}–{fmt(hi)}" if lo is not None and hi is not None else fmt(mid)
        name = "revenue" if item["metric"] == "revenue" else ("adj. EPS" if item["basis"] == "adjusted" else "GAAP EPS")
        parts.append(f"{name} {val}")
    return "Guidance: " + ", ".join(parts) + "." if parts else ""


def message(ticker: str, res: dict, cmp: dict, *, caught_up: bool = False) -> tuple[str, str, str]:
    """(title, body, severity)."""
    label = res.get("fiscal_label") or (f"quarter ended {res['period_end']}" if res.get("period_end") else "results")
    head = cmp.get("headline")
    if cmp.get("eps_verdict") and cmp.get("rev_verdict"):
        verdicts = f"{cmp['eps_verdict']} on EPS · {cmp['rev_verdict']} on revenue"
    elif head:
        verdicts = f"{head} on {'EPS' if cmp.get('eps_verdict') else 'revenue'}"
    else:
        verdicts = "reported"
    title = f"{'Missed earlier: ' if caught_up else ''}{ticker} {label}: {verdicts}"
    eps_name = {"adjusted": "Adj. EPS", "gaap": "GAAP EPS", "provider": "EPS"}.get(cmp.get("eps_basis"), "EPS")
    bits = []
    if res.get("revenue") is not None:
        label_rev = "Net sales" if res.get("revenue_basis") == "net_sales" else "Revenue"
        bits.append(f"{label_rev} {_money(res['revenue'])}{_pct(res.get('revenue_yoy'))}"
                    + (f" vs {_money(cmp['rev_est'])} est" if cmp.get("rev_est") else ""))
    if cmp.get("eps_actual") is not None:
        bits.append(f"{eps_name} {_eps(cmp['eps_actual'])}" + (f" vs {_eps(cmp['eps_est'])} est" if cmp.get("eps_est") is not None else ""))
    if cmp.get("eps_basis") == "adjusted" and res.get("eps_gaap") is not None:
        bits.append(f"GAAP EPS {_eps(res['eps_gaap'])}")
    if res.get("net_income") is not None:
        bits.append(f"Net {'loss' if res['net_income'] < 0 else 'income'} {_money(abs(res['net_income']))}")
    body = " · ".join(bits) + "."
    g = _guide_line(res.get("guidance") or [])
    if g:
        body += " " + g
    src = SOURCE_LABEL.get(res.get("source"), res.get("source") or "")
    body += (f" Source: {src}." if res.get("verified") else
             f" From {src}; not yet confirmed by the company's filing.")
    sev = "watch" if head == "MISS" else "info"
    return title[:160], body[:600], sev


# ── recording and notifying ────────────────────────────────────────────────
def _existing(conn, rid: str) -> dict | None:
    row = conn.execute("SELECT * FROM earnings_results WHERE id = ?", (rid,)).fetchone()
    return dict(row) if row else None


def _saved_data(row) -> dict:
    try:
        data = json.loads(row["data"])
    except (TypeError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _needs_release_reparse(row: dict) -> bool:
    if not row["verified"]:
        return False
    return _saved_data(row).get("release_parse_version") != ep.RELEASE_PARSE_VERSION


def record(conn, ticker: str, res: dict, ev: dict | None, now: datetime) -> tuple[dict | None, bool]:
    """Store a result. Returns (row, is_new). An official result replaces a
    provider-only one for the same period without a second notification."""
    q, y = res.get("fiscal_quarter"), res.get("fiscal_year")
    if not q and res.get("period_end") and res.get("fye"):
        q, y = ep.fiscal_period(res["period_end"], res["fye"])
    if not q and ev and ev.get("fiscal_quarter"):
        q, y = ev.get("fiscal_quarter"), ev.get("fiscal_year")
    res = {**res, "fiscal_quarter": q, "fiscal_year": y}
    res["fiscal_label"] = fiscal_label(res)
    event_date = (ev or {}).get("event_date") or res.get("event_date") or res.get("filed")
    rid = period_key(ticker, res.get("period_end"), event_date)
    key = rid.split("|", 1)[1]
    verified = bool(res.get("verified"))
    # An exhibit keeps its existing ID when a reparse recovers its period end.
    match = conn.execute(
        "SELECT * FROM earnings_results WHERE ticker=? AND "
        "(accn=? OR url=? OR period_key=?) "
        "ORDER BY CASE WHEN accn=? OR url=? THEN 0 ELSE 1 END, verified DESC LIMIT 1",
        (ticker, res.get("accn"), res.get("url"), key, res.get("accn"), res.get("url"))).fetchone()
    old = dict(match) if match else None
    if not verified and event_date:
        official = conn.execute(
            "SELECT * FROM earnings_results WHERE ticker=? AND verified=1 AND COALESCE(event_date, filed)=?",
            (ticker, event_date)).fetchone()
        if official:
            return dict(official), False
    same_release = old and any(res.get(field) and res[field] == old[field] for field in ("accn", "url"))
    reparse = (verified and same_release and _needs_release_reparse(old)
               and res.get("release_parse_version") == ep.RELEASE_PARSE_VERSION)
    if old and (not verified or (old["verified"] and not reparse)):
        return old, False
    if reparse:
        previous = _saved_data(old)
        if not q:
            res["fiscal_quarter"], res["fiscal_year"] = previous.get("fiscal_quarter"), previous.get("fiscal_year")
            res["fiscal_label"] = fiscal_label(res) or old.get("fiscal_label")
        saved = previous.get("compare") or {}
        ev = dict(ev or {})
        for metric in ("eps", "rev"):
            if ev.get(metric + "_est") is None:
                ev[metric + "_est"] = saved.get(metric + "_consensus", saved.get(metric + "_est"))
                ev[metric + "_est_basis"] = saved.get(metric + "_est_basis")
    data = {k: v for k, v in res.items() if k not in ("fye",)}
    data["compare"] = compare(res, ev)
    if old:
        conn.execute("UPDATE earnings_results SET period_key=?, period_end=COALESCE(?, period_end), source=?, "
                     "verified=1, accn=?, url=?, data=?, fiscal_label=?, filed=? WHERE id=?",
                     (key, res.get("period_end"), res["source"], res.get("accn"), res.get("url"),
                      json.dumps(data, default=str), res["fiscal_label"], res.get("filed"), old["id"]))
        corrected = _existing(conn, old["id"])
        if reparse and corrected:
            try:
                _revise_inbox(conn, corrected)
                publish_verified(conn, corrected, now)
            except Exception:
                conn.rollback()
                raise
        conn.commit()
        return corrected, False
    try:
        cur = conn.execute(
            "INSERT INTO earnings_results (id, ticker, period_key, fiscal_label, period_end, event_date, filed, detected_at, "
            "source, verified, accn, url, data, notified_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,NULL) ON CONFLICT (id) DO NOTHING",
            (rid, ticker, key, res["fiscal_label"], res.get("period_end"), event_date, res.get("filed"),
             now.isoformat(timespec="seconds"), res["source"], int(verified), res.get("accn"),
             res.get("url"), json.dumps(data, default=str)))
        conn.commit()
        inserted = getattr(cur, "rowcount", 1) != 0
    except Exception as exc:
        logger.debug("earnings result insert %s: %s", rid, exc)
        inserted = False
    return _existing(conn, rid), inserted


def publish_verified(conn, row: dict, now: datetime) -> bool:
    """Update the same result in the hub and refresh consumers on new evidence."""
    try:
        import intel_hub
        data = json.loads(row["data"]) if isinstance(row.get("data"), str) else (row.get("data") or {})
        cmp = data.get("compare") or {}
        title, body, _sev = message(row["ticker"], {**data, "verified": True, "source": row.get("source")}, cmp)
        return intel_hub.publish(conn, "earnings.verified", row["ticker"], row["id"], {
            "result_id": row["id"], "fiscal_label": row.get("fiscal_label"), "period_end": row.get("period_end"),
            "source": SOURCE_LABEL.get(row.get("source"), row.get("source")), "url": row.get("url"),
            "title": title, "body": body, "eps_verdict": cmp.get("eps_verdict"), "rev_verdict": cmp.get("rev_verdict"),
            "evidence": intel_hub.digest(data)},
            now=now, replace_if_changed=True)
    except Exception as exc:
        logger.debug("intel publish %s: %s", row.get("id"), exc)
        return False


def _revise_inbox(conn, row: dict) -> None:
    """Replace the scanner's persisted notice in place. Never send it again."""
    import notify_inbox

    notify_inbox.ensure_tables(conn)
    ticker = row["ticker"]
    data = _saved_data(row)
    url = f"/earnings?focus={ticker}#result-{ticker}"
    candidates = conn.execute("SELECT id, user_id, title FROM notifications WHERE kind='calendar' AND url=?",
                              (url,)).fetchall()
    for notice in candidates:
        if notice["id"] != notify_inbox.notification_id(notice["user_id"], f"earnres|{row['id']}"):
            continue
        title, body, severity = message(ticker, {**data, "verified": True, "source": row["source"]},
                                        data.get("compare") or {},
                                        caught_up=notice["title"].startswith("Missed earlier:"))
        conn.execute("UPDATE notifications SET title=?, body=?, severity=? WHERE id=?",
                     (notify_inbox._clean(title, 160), notify_inbox._clean(body, 600), severity, notice["id"]))


def notify(conn, row: dict, followers: list[int], now: datetime, *, push=None, add=None) -> dict:
    """In-app for every follower, browser push where allowed. Idempotent: the
    inbox and push delivery tables both reject a second copy of the same key."""
    import notify_inbox
    add = add or notify_inbox.add
    data = json.loads(row["data"]) if isinstance(row.get("data"), str) else (row.get("data") or {})
    filed = data.get("filed") or row.get("filed")
    stale = False
    try:
        stale = bool(filed) and now - datetime.fromisoformat(f"{filed}T16:00:00").replace(tzinfo=ET_ZONE) > PUSH_FRESH
    except ValueError:
        pass
    title, body, sev = message(row["ticker"], {**data, "verified": bool(row["verified"]), "source": row["source"]},
                               data.get("compare") or {}, caught_up=stale)
    key = f"earnres|{row['id']}"
    url = f"/earnings?focus={row['ticker']}#result-{row['ticker']}"
    out = {"inbox": 0, "push": 0}
    for uid in followers or [0]:
        if _told_by_old_path(conn, uid, row, now):
            continue
        if add("calendar", title, body, url=url, ticker=row["ticker"], severity=sev, user_id=uid, key=key, now=now):
            out["inbox"] += 1
        if not stale and uid:
            try:
                out["push"] += (push or _push)(conn, uid, key, {"title": title, "body": body, "url": url,
                                                                 "tag": f"earn-{row['ticker']}"}, now)
            except Exception as exc:
                log(conn, "warn", f"push failed: {exc}", source="push", ticker=row["ticker"], now=now)
    conn.execute("UPDATE earnings_results SET notified_at=? WHERE id=?", (now.isoformat(timespec="seconds"), row["id"]))
    conn.commit()
    return out


def _told_by_old_path(conn, user_id: int, row: dict, now: datetime) -> bool:
    """Before this scanner, the 5-minute cron and calendar push wrote
    "{T} reported ..." items. A user who already got one for this report is
    not told again by the scanner's first sweep after deploy."""
    t = row["ticker"]
    try:
        since = (datetime.fromisoformat(str(row.get("event_date") or row.get("filed"))[:10]) - timedelta(days=1)).date().isoformat()
    except ValueError:
        return False
    try:
        hit = conn.execute(
            "SELECT 1 FROM notifications WHERE user_id = ? AND kind = 'calendar' AND created_at >= ? "
            "AND (title LIKE ? OR title LIKE ? OR title LIKE ? OR title LIKE ?) LIMIT 1",
            (int(user_id), since, f"{t} reported%", f"{t} beat%", f"{t} missed%", f"{t} in line%")).fetchone()
        return bool(hit)
    except Exception:
        return False


def _push(conn, user_id: int, key: str, payload: dict, now: datetime) -> int:
    """Browser push for one result, to every device of one user. Honours the
    user's push switch, quiet hours and the "earnings results" trigger. Not
    counted against the daily cap: a result for a company you watch is the
    alert the cap exists to protect, and the number is bounded by your list."""
    import os
    import browser_push as bp
    import calendar_alerts
    if os.environ.get("BROWSER_PUSH_ENABLED", "1").lower() in {"0", "false", "no", "off"}:
        return 0
    pref = conn.execute("SELECT * FROM browser_push_preferences WHERE user_id=? AND enabled=1", (user_id,)).fetchone()
    if not pref:
        return 0
    pref = dict(pref)
    triggers = calendar_alerts.parse_prefs(pref.get("calendar_triggers"), calendar_alerts.DEFAULT_TRIGGERS)
    if "earnings_results" not in triggers or bp._is_quiet(pref, now):
        return 0
    subs = [dict(r) for r in conn.execute(
        "SELECT * FROM browser_push_subscriptions WHERE user_id=? AND enabled=1", (user_id,)).fetchall()]
    result = {"push_sent": 0, "push_errors": []}
    for sub in subs:
        bp._send_one(conn, now=now, result=result, user_id=user_id, subscription=sub, key=key, payload=payload,
                     table="calendar_alert_deliveries", inbox=False)
    return result["push_sent"]


# ── the scan ───────────────────────────────────────────────────────────────
class Scanner:
    def __init__(self, conn=None, *, fetch_get=None, sleep=time.sleep, calendar=None, watch=None,
                 cik_lookup=_cik, finnhub_key=None, fmp_key=None, push=None, add=None, get=None, put=None):
        import os
        self.conn, self._owns = _get_conn(conn)
        ensure_tables(self.conn)
        self.health = Health.load(get)
        self._put = put
        self.fetch = Fetcher(self.health, get=fetch_get, sleep=sleep)
        self._calendar, self._watch = calendar, watch
        self.cik_lookup = cik_lookup
        self.finnhub_key = finnhub_key if finnhub_key is not None else os.environ.get("FINNHUB_API_KEY", "").strip()
        self.fmp_key = fmp_key if fmp_key is not None else os.environ.get("FMP_API_KEY", "").strip()
        self.push, self.add = push, add

    def close(self):
        if self._owns:
            self.conn.close()

    # who watches what
    def watchers(self) -> dict[str, list[int]]:
        if self._watch is not None:
            by = self._watch
        else:
            import inbox_feeds
            by = inbox_feeds.watch_by_user(self.conn)
        out: dict[str, list[int]] = {}
        for uid, tickers in by.items():
            for t in tickers:
                out.setdefault(t.upper(), []).append(int(uid))
        return out

    def refresh_events(self, watch: set[str], now: datetime) -> None:
        try:
            if self._calendar is not None:
                cal = self._calendar() if callable(self._calendar) else self._calendar
            else:
                import intel_engine
                cal = intel_engine.fetch_earnings_calendar(sorted(watch) or None)
            n = store_events(self.conn, _calendar_rows(cal), watch, now)
            self.health.ok("calendar", now)
            self.health.data["events_stored"] = n
        except Exception as exc:
            self.health.fail("calendar", now, f"{type(exc).__name__}: {exc}")
            log(self.conn, "error", f"calendar refresh failed: {exc}", source="calendar", now=now)

    def events(self, watch: set[str], since: date) -> list[dict]:
        rows = self.conn.execute("SELECT * FROM earnings_events WHERE event_date >= ?", (since.isoformat(),)).fetchall()
        return [dict(r) for r in rows if r["ticker"] in watch]

    def _has_result(self, ticker: str, ev: dict | None) -> bool:
        rows = self.conn.execute("SELECT event_date, period_end, verified FROM earnings_results WHERE ticker = ?",
                                 (ticker,)).fetchall()
        if not ev:
            return False
        d = date.fromisoformat(ev["event_date"])
        for r in rows:
            try:
                rd = date.fromisoformat(str(r["event_date"])[:10])
            except ValueError:
                continue
            if abs((rd - d).days) <= 3 and r["verified"]:
                return True
        return False

    def _seen(self, ticker: str) -> tuple[set, set]:
        rows = [r for r in self.conn.execute(
            "SELECT accn, url, verified, period_end, data FROM earnings_results WHERE ticker = ?", (ticker,)).fetchall()
                if not _needs_release_reparse(r)]
        return {r["accn"] for r in rows if r["accn"]}, {r["url"] for r in rows if r["url"]}

    def _event_for(self, ticker: str, res: dict, events: list[dict]) -> dict | None:
        """The scheduled event this result answers: the nearest within a few days."""
        when = res.get("filed") or res.get("event_date")
        best, gap = None, 99
        for ev in events:
            if ev["ticker"] != ticker:
                continue
            try:
                g = abs((date.fromisoformat(ev["event_date"]) - date.fromisoformat(str(when)[:10])).days)
            except (TypeError, ValueError):
                continue
            if g <= 4 and g < gap:
                best, gap = ev, g
        return best

    def ir_feed(self, ticker: str) -> str | None:
        row = self.conn.execute("SELECT url FROM earnings_ir_feeds WHERE ticker = ?", (ticker,)).fetchone()
        return row["url"] if row else SEED_IR_FEEDS.get(ticker)

    def scan_ticker(self, ticker: str, since: str, events: list[dict], now: datetime, *, providers: bool) -> list[dict]:
        """One company, every source in order. Returns newly recorded results."""
        found: list[dict] = []
        accns, urls = self._seen(ticker)
        official = False
        try:
            for r in from_sec(ticker, since, self.fetch, seen_accns=accns, cik_lookup=self.cik_lookup):
                if r.get("unreadable") or not r.get("is_results"):
                    _NOT_RESULTS.add(r.get("accn"))
                    log(self.conn, "info", f"8-K {r.get('accn')} filed {r.get('filed')} has no readable results "
                        f"(preliminary or other Item 2.02)", source="sec", ticker=ticker, now=now)
                    continue
                found.append(r)
                official = True
        except Exception as exc:
            log(self.conn, "error", str(exc), source="sec", ticker=ticker, now=now)
        feed = self.ir_feed(ticker)
        if feed:
            try:
                for r in from_ir(ticker, feed, since, self.fetch, seen_urls=urls):
                    same = next((item for item in found if item.get("period_end")
                                 and item["period_end"] == r.get("period_end")), None)
                    if same:
                        issues = ep.validation_issues(same, r, "SEC exhibit and investor-relations release disagree")
                        if issues:
                            same["validation_issues"] = {**(same.get("validation_issues") or {}), **issues}
                        same["corroborating_release_url"] = r["url"]
                    elif not official:
                        found.append(r)
                official = official or bool(found)
            except Exception as exc:
                log(self.conn, "error", str(exc), source="ir", ticker=ticker, now=now)
        if providers and not official:
            for name, fn in (("finnhub", lambda: from_finnhub(ticker, self.fetch, self.finnhub_key)),
                             ("fmp", lambda: from_fmp(ticker, self.fetch, self.fmp_key, self.health, now))):
                try:
                    rows = fn()
                except Exception as exc:
                    log(self.conn, "error", str(exc), source=name, ticker=ticker, now=now)
                    continue
                hit = self._provider_match(ticker, rows, events)
                if hit:
                    found.append(hit)
                    break
        new = []
        for r in found:
            ev = self._event_for(ticker, r, events)
            row, is_new = record(self.conn, ticker, r, ev, now)
            if row and row.get("verified"):
                publish_verified(self.conn, row, now)
            if row and is_new:
                new.append(row)
                log(self.conn, "info", f"detected {row.get('fiscal_label') or row['period_key']} from "
                    f"{SOURCE_LABEL.get(row['source'], row['source'])}", source=row["source"], ticker=ticker, now=now)
        return new

    def reprocess_saved(self, now: datetime, *, limit: int = 6) -> int:
        """Reparse stored releases in small batches, including unwatched tickers."""
        state = self.health.data
        cursor_key = f"release_reparse_cursor_{ep.RELEASE_PARSE_VERSION}"
        cursor = state.get(cursor_key) or ""
        rows = self.conn.execute(
            "SELECT * FROM earnings_results WHERE verified=1 AND id>? AND url IS NOT NULL "
            "ORDER BY id LIMIT ?", (cursor, 150)).fetchall()
        attempts = updated = 0
        for raw in rows:
            row = dict(raw)
            state[cursor_key] = row["id"]
            if not _needs_release_reparse(row):
                continue
            try:
                url = urlsplit(row["url"])
                accession = (row["accn"] or "").replace("-", "")
                if row["source"] == "sec":
                    allowed = (url.hostname == "www.sec.gov" and accession
                               and re.fullmatch(r"/Archives/edgar/data/[0-9]+/" + re.escape(accession) + r"/[^/]+\.html?", url.path))
                elif row["source"] == "ir":
                    allowed = url.hostname == urlsplit(self.ir_feed(row["ticker"]) or "").hostname
                else:
                    allowed = False
                if not allowed or url.scheme != "https" or url.username or url.port not in (None, 443):
                    continue
                attempts += 1
                doc = self.fetch.get(row["source"], row["url"], timeout=20,
                                     headers=SEC_HEADERS if row["source"] == "sec" else None)
                if doc is not None:
                    parsed = ep.parse(doc.text)
                    if parsed.get("is_results"):
                        previous = _saved_data(row)
                        # Retain release identity and fiscal metadata, never old extracted actuals.
                        meta = {k: previous[k] for k in ("accepted", "amended", "title", "public_release_date") if k in previous}
                        for k in ("period_end", "fiscal_quarter", "fiscal_year"):
                            if previous.get(k) is not None and k not in parsed:
                                meta[k] = previous[k]
                        result = {**meta, **parsed, "verified": True,
                                  "release_parse_version": ep.RELEASE_PARSE_VERSION,
                                  **{k: row[k] for k in ("url", "accn", "source", "filed", "event_date")}}
                        event = self.conn.execute("SELECT * FROM earnings_events WHERE ticker=? AND event_date=?",
                                                  (row["ticker"], row["event_date"])).fetchone()
                        saved, _ = record(self.conn, row["ticker"], result, dict(event) if event else None, now)
                        if saved and not _needs_release_reparse(saved):
                            updated += 1
            except Exception as exc:
                log(self.conn, "warn", f"Saved release repair failed: {type(exc).__name__}",
                    ticker=row["ticker"], now=now)
            if attempts >= limit:
                break
        if not rows:
            state[cursor_key] = ""
        return updated

    def _provider_match(self, ticker: str, rows: list[dict], events: list[dict]) -> dict | None:
        """A provider actual for the quarter a scheduled event reports."""
        for ev in sorted((e for e in events if e["ticker"] == ticker), key=lambda e: e["event_date"], reverse=True):
            d = date.fromisoformat(ev["event_date"])
            for r in rows:
                if r.get("event_date"):
                    try:
                        if abs((date.fromisoformat(r["event_date"]) - d).days) <= 3:
                            return {**r, "filed": ev["event_date"], "event_date": ev["event_date"]}
                    except ValueError:
                        continue
                elif r.get("period_end"):
                    reported = (r.get("fiscal_quarter"), r.get("fiscal_year"))
                    scheduled = (ev.get("fiscal_quarter"), ev.get("fiscal_year"))
                    if all(reported) and all(scheduled) and reported != scheduled:
                        continue
                    try:
                        # Older quarter-end records without a release date can
                        # belong to the previous report.
                        max_lag = 100 if all(reported) and reported == scheduled else 75
                        if 0 <= (d - date.fromisoformat(r["period_end"])).days <= max_lag:
                            return {**r, "filed": ev["event_date"], "event_date": ev["event_date"]}
                    except ValueError:
                        continue
        return None

    def pending_notifications(self, followers: dict[str, list[int]], now: datetime) -> int:
        rows = self.conn.execute(
            "SELECT r.* FROM earnings_results r WHERE r.notified_at IS NULL AND "
            "(r.verified=1 OR NOT EXISTS (SELECT 1 FROM earnings_results v "
            "WHERE v.ticker=r.ticker AND v.verified=1 "
            "AND COALESCE(v.event_date,v.filed)=COALESCE(r.event_date,r.filed)))").fetchall()
        n = 0
        for raw in rows:
            row = dict(raw)
            if not followers.get(row["ticker"]):
                continue
            # Provider-only results are only looked for after PROVIDER_GRACE,
            # and their text says they are not yet confirmed by a filing.
            res = notify(self.conn, row, followers[row["ticker"]], now, push=self.push, add=self.add)
            n += res["inbox"]
        return n

    def tick(self, now: datetime | None = None, *, force_sweep: bool = False, last_poll: dict | None = None) -> dict:
        """One pass. Safe to call from several processes: every write is
        keyed, every notification deduplicated."""
        now = now or _now()
        state = self.health.data
        last_poll = last_poll if last_poll is not None else {}
        out = {"polled": [], "swept": 0, "new": 0, "notified": 0}
        followers = self.watchers()
        watch = set(followers)
        state["last_tick"] = now.isoformat(timespec="seconds")
        state["watch_count"] = len(watch)
        repair_due = force_sweep or _age(state.get("last_release_repair"), now) >= SWEEP_EVERY
        if not watch:
            if repair_due:
                out["reprocessed"] = self.reprocess_saved(now)
                state["last_release_repair"] = now.isoformat(timespec="seconds")
            self.health.save(self._put)
            return out
        if force_sweep or _age(state.get("last_events"), now) >= EVENTS_EVERY:
            self.refresh_events(watch, now)
            state["last_events"] = now.isoformat(timespec="seconds")
        today = now.astimezone(ET_ZONE).date()
        events = self.events(watch, today - timedelta(days=BACKFILL_DAYS))
        hot = []
        for ev in events:
            iv = poll_interval(ev, now)
            if iv is None or self._has_result(ev["ticker"], ev):
                continue
            key = ev["ticker"]
            if (now.timestamp() - last_poll.get(key, 0)) < iv:
                continue
            opened = window_opened(ev, now)
            providers = bool(opened and (now - opened).total_seconds() >= PROVIDER_GRACE
                             and now.timestamp() - last_poll.get("prov:" + key, 0) >= PROVIDER_EVERY)
            since = (date.fromisoformat(ev["event_date"]) - timedelta(days=1)).isoformat()
            new = self.scan_ticker(key, since, events, now, providers=providers)
            last_poll[key] = now.timestamp()
            if providers:
                last_poll["prov:" + key] = now.timestamp()
            out["polled"].append(key)
            out["new"] += len(new)
            if iv <= 120:
                hot.append(key)
        state["hot"] = hot
        if force_sweep or _age(state.get("last_sweep"), now) >= SWEEP_EVERY:
            since = (today - timedelta(days=BACKFILL_DAYS)).isoformat()
            for t in sorted(watch):
                if t in out["polled"]:
                    continue
                past = [e for e in events if e["ticker"] == t and date.fromisoformat(e["event_date"]) <= today]
                providers = any(window_opened(e, now) and not self._has_result(t, e) for e in past)
                out["new"] += len(self.scan_ticker(t, since, events, now, providers=providers))
                out["swept"] += 1
            state["last_sweep"] = now.isoformat(timespec="seconds")
            _prune_log(self.conn)
        out["notified"] = self.pending_notifications(followers, now)
        if repair_due:
            out["reprocessed"] = self.reprocess_saved(now)
            state["last_release_repair"] = now.isoformat(timespec="seconds")
        if out["new"] or out["notified"]:
            state["last_detection"] = now.isoformat(timespec="seconds")
        state["last_tick_ok"] = now.isoformat(timespec="seconds")
        self.health.save(self._put)
        return out


def _age(stamp: str | None, now: datetime) -> float:
    if not stamp:
        return 1e9
    try:
        return (now - datetime.fromisoformat(stamp)).total_seconds()
    except ValueError:
        return 1e9


# ── reading results for pages ──────────────────────────────────────────────
DATA_FIELDS = ("revenue", "revenue_prior", "revenue_yoy", "net_income", "net_income_prior", "net_income_yoy",
               "eps_gaap", "eps_gaap_prior", "eps_gaap_yoy", "eps_adj", "eps_adj_prior", "eps_adj_yoy",
               "eps_provider", "period_end", "fiscal_quarter", "fiscal_year", "fiscal_label", "filed")
COMPARE_FIELDS = ("eps_basis", "eps_actual", "eps_est", "rev_est", "eps_verdict", "rev_verdict",
                  "eps_surprise", "rev_surprise", "eps_surprise_pct", "rev_surprise_pct",
                  "eps_consensus", "rev_consensus", "eps_est_basis", "rev_est_basis", "headline")


def recent_results(tickers=None, *, days: int = 3, conn=None, now: datetime | None = None) -> list[dict]:
    """Detected results from the last `days` days, newest first, ready for pages."""
    conn, owns = _get_conn(conn)
    try:
        ensure_tables(conn)
        since = ((now or _now()).astimezone(ET_ZONE).date() - timedelta(days=days)).isoformat()
        rows = conn.execute("SELECT * FROM earnings_results WHERE COALESCE(event_date, filed, '') >= ? "
                            "ORDER BY detected_at DESC", (since,)).fetchall()
        sessions = {f"{r['ticker']}|{r['event_date']}": r["session"] for r in conn.execute(
            "SELECT ticker, event_date, session FROM earnings_events WHERE event_date >= ?", (since,)).fetchall()}
    except Exception as exc:
        logger.debug("earnings results read: %s", exc)
        return []
    finally:
        if owns:
            conn.close()
    want = {t.upper() for t in tickers} if tickers else None
    verified_events = {(r["ticker"], r["event_date"] or r["filed"]) for r in rows if r["verified"]}
    out = []
    for r in rows:
        r = dict(r)
        if want is not None and r["ticker"] not in want:
            continue
        event_date = r["event_date"] or r["filed"]
        if not r["verified"] and event_date and (r["ticker"], event_date) in verified_events:
            continue
        try:
            data = json.loads(r["data"]) if r.get("data") else {}
        except (TypeError, ValueError):
            data = {}
        # Every field the pages read, present (None when unknown): a provider-only
        # result has no revenue or GAAP EPS, and a missing key used to 500 the page.
        for k in DATA_FIELDS:
            data.setdefault(k, None)
        data["guidance"] = data.get("guidance") or []
        stored = data.get("compare") or {}
        if r["verified"] and "eps_consensus" not in stored:
            stored = compare(data, stored)
        cmp = {**dict.fromkeys(COMPARE_FIELDS), **stored}
        data["compare"] = cmp
        title, body, sev = message(r["ticker"], {**data, "verified": bool(r["verified"]), "source": r["source"]}, cmp)
        out.append({**r, "data": data, "compare": cmp, "title": title, "body": body, "severity": sev,
                    "session": sessions.get(f"{r['ticker']}|{r.get('event_date')}")})
    return out


def overlay_calendar_rows(rows: list[dict], results: list[dict]) -> list[dict]:
    """Attach detected results to calendar rows (or add the row if the
    calendar already dropped it), so the strip and Earnings Center show them."""
    rows = list(rows or [])
    for res in results:
        t = res["ticker"]
        day = res.get("event_date") or res.get("filed")
        cmp = res.get("compare") or {}
        scan = {"verdict": (cmp.get("headline") or "").lower() or None, "title": res["title"], "body": res["body"],
                "eps_basis": cmp.get("eps_basis"), "eps_verdict": cmp.get("eps_verdict"),
                "revenue_basis": (res.get("data") or {}).get("revenue_basis"),
                "rev_verdict": cmp.get("rev_verdict"), "fiscal_label": res.get("fiscal_label"),
                "verified": bool(res.get("verified")), "source": res.get("source")}
        match = None
        for r in rows:
            if r.get("kind") == "EARNINGS" and str(r.get("ticker") or "").upper() == t:
                try:
                    if abs((date.fromisoformat(str(r.get("date"))[:10]) - date.fromisoformat(str(day)[:10])).days) <= 3:
                        match = r
                        break
                except (TypeError, ValueError):
                    continue
        if match is None:
            match = {"kind": "EARNINGS", "ticker": t, "date": str(day)[:10], "on_watchlist": True,
                     "time_code": {"BMO": "bmo", "AMC": "amc", "DMH": "dmh"}.get(res.get("session") or "", ""), "eps_est": cmp.get("eps_est"), "title": f"{t} Earnings", "company_name": t,
                     "days_away": None, "impact": "HIGH"}
            rows.append(match)
        match["scan"] = scan
        match["eps_actual"] = cmp.get("eps_actual")
        match["eps_est"] = cmp.get("eps_est")
    return rows


def status(conn=None, now: datetime | None = None) -> dict:
    """Everything the health page shows."""
    now = now or _now()
    conn, owns = _get_conn(conn)
    try:
        ensure_tables(conn)
        h = Health.load().data
        today = now.astimezone(ET_ZONE).date()
        events = [dict(r) for r in conn.execute(
            "SELECT * FROM earnings_events WHERE event_date >= ? AND event_date <= ? ORDER BY event_date, ticker",
            ((today - timedelta(days=2)).isoformat(), (today + timedelta(days=14)).isoformat())).fetchall()]
        log_rows = [dict(r) for r in conn.execute(
            "SELECT * FROM earnings_scan_log ORDER BY at DESC LIMIT 120").fetchall()]
        feeds = {**SEED_IR_FEEDS, **{r["ticker"]: r["url"] for r in conn.execute("SELECT * FROM earnings_ir_feeds").fetchall()}}
    finally:
        if owns:
            conn.close()
    for ev in events:
        ev["interval"] = poll_interval(ev, now)
    last = h.get("last_tick_ok")
    alive = last is not None and _age(last, now) < 5 * TICK_SECONDS
    return {"health": h, "alive": alive, "events": events, "log": log_rows,
            "results": recent_results(days=14, now=now), "feeds": feeds,
            "sources": [{"name": s, **(h.get("sources") or {}).get(s, {})} for s in SOURCES]}


def set_feed(ticker: str, url: str | None, conn=None) -> None:
    conn, owns = _get_conn(conn)
    try:
        ensure_tables(conn)
        conn.execute("DELETE FROM earnings_ir_feeds WHERE ticker = ?", (ticker.upper(),))
        if url:
            conn.execute("INSERT INTO earnings_ir_feeds (ticker, url, added_at) VALUES (?,?,?)",
                         (ticker.upper(), url, _now().isoformat(timespec="seconds")))
        conn.commit()
    finally:
        if owns:
            conn.close()


# ── running it ─────────────────────────────────────────────────────────────
_THREAD: threading.Thread | None = None
_LOCK = threading.Lock()
_LAST_POLL: dict = {}


INTEL_EVENTS_PER_TICK = 3


def run_once(**kw) -> dict:
    s = Scanner(**{k: v for k, v in kw.items() if k not in ("now", "force_sweep")})
    try:
        now = kw.get("now") or _now()
        out = s.tick(now, force_sweep=kw.get("force_sweep", False), last_poll=_LAST_POLL)
        # One verified release → every feature that cares (M.C.F.F., thesis,
        # quarter history). Runs after notifications so a slow consumer never
        # delays the alert itself.
        try:
            import intel_hub
            # A few events per tick: each can rebuild a scorecard, and the
            # tick runs inside a web worker. The rest wait for the next minute.
            out["intel"] = intel_hub.process_pending(s.conn, limit=INTEL_EVENTS_PER_TICK)
            # Use the normal event sweep cadence for release-to-filing follow-up.
            if s.health.data.get("last_events") == now.isoformat(timespec="seconds"):
                import intrinsic_research
                intrinsic_research.recheck_pending(s.conn, now=now)
        except Exception as exc:
            log(s.conn, "error", f"intel hub: {type(exc).__name__}: {exc}", source="intel")
        return out
    finally:
        s.close()


def _loop() -> None:
    from background_leader import is_leader
    while True:
        started = time.monotonic()
        try:
            if is_leader():
                run_once()
        except Exception as exc:
            logger.warning("earnings scanner tick failed: %s", exc)
            try:
                conn, _ = _get_conn()
                ensure_tables(conn)
                log(conn, "error", f"tick failed: {type(exc).__name__}: {exc}", source="scanner")
                conn.close()
            except Exception:
                pass
        time.sleep(max(5.0, TICK_SECONDS - (time.monotonic() - started)))


def start_background() -> bool:
    """Start the scanner loop once per process. Only the leader worker scans."""
    global _THREAD
    with _LOCK:
        if _THREAD and _THREAD.is_alive():
            return False
        _THREAD = threading.Thread(target=_loop, daemon=True, name="earnings-scanner")
        _THREAD.start()
        return True
