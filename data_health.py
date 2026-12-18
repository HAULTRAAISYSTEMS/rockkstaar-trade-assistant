"""Data health: is each outside data source answering, and how fresh is it?

The app calls a dozen providers from many modules. Instead of editing every
call site, this wraps the HTTP clients they use (requests, httpx and urllib) once
at start-up and records, per provider, the last success, the last failure and
its reason, rate limits and counts. Nothing about the request or response
body is kept — only the host, status and time.

State is kept in memory per worker and written to the `provider_status`
table at most once a minute per provider, so the admin page sees every
worker's view without a write on every call.
"""
from __future__ import annotations

import logging
import threading
import time
from datetime import datetime, timezone
from urllib.parse import urlsplit
from provider_guard import guard, blocked_error
from provider_redaction import redact, install as install_redaction

logger = logging.getLogger(__name__)

# host suffix → (provider key, label, what it feeds)
PROVIDERS = [
    ("alpaca.markets", "alpaca", "Alpaca", "Market bars and quotes"),
    ("finnhub.io", "finnhub", "Finnhub", "Quotes, financials, news"),
    ("polygon.io", "polygon", "Polygon", "Market data, news"),
    ("nasdaq.com", "nasdaq", "Nasdaq", "Market calendars"),
    ("schwabapi.com", "schwab", "Charles Schwab", "Accounts, positions, live quotes"),
    ("financialmodelingprep.com", "fmp", "Financial Modeling Prep", "Fundamentals, news"),
    ("sec.gov", "sec", "SEC EDGAR", "Filings and company facts"),
    ("stlouisfed.org", "fred", "FRED (Federal Reserve)", "Rates, liquidity, macro"),
    ("finance.yahoo.com", "yahoo", "Yahoo Finance", "History, benchmark, fallback quotes"),
    ("anthropic.com", "anthropic", "Anthropic (AI)", "AI drafts, briefs, chat"),
    ("snaptrade.com", "snaptrade", "SnapTrade", "Other brokerages"),
    ("benzinga.com", "benzinga", "Benzinga", "News"),
    ("cnn.io", "cnn", "CNN Fear & Greed", "Market mood"),
]
STALE_AFTER = 6 * 3600          # no success in 6h with recent failures → stale
FLUSH_EVERY = 60

_lock = threading.Lock()
_state: dict[str, dict] = {}
_flushed: dict[str, float] = {}
_installed = False


def provider_for(url: str) -> str | None:
    try:
        host = (urlsplit(str(url)).hostname or "").lower()
    except Exception:
        return None
    for suffix, key, _, _ in PROVIDERS:
        if host == suffix or host.endswith("." + suffix):
            return key
    return None


def record(provider: str, ok: bool, status: int | None = None, error: str = "",
           now: float | None = None) -> None:
    now = time.time() if now is None else now
    with _lock:
        s = _state.setdefault(provider, {"ok_count": 0, "fail_count": 0, "rate_limited": 0,
                                         "last_ok": None, "last_fail": None, "last_error": ""})
        if ok:
            s["ok_count"] += 1
            s["last_ok"] = now
        else:
            s["fail_count"] += 1
            s["last_fail"] = now
            s["last_error"] = redact(error or (f"HTTP {status}" if status else "error"))[:160]
            if status == 429:
                s["rate_limited"] += 1
        due = now - _flushed.get(provider, 0) >= FLUSH_EVERY
        if due:
            _flushed[provider] = now
            snap = dict(s)
    if due:
        _flush(provider, snap)


def _observe(url, status=None, exc=None):
    try:
        provider = provider_for(url)
        if not provider:
            return
        if exc is not None:
            record(provider, False, error=type(exc).__name__)
        else:
            record(provider, status is not None and status < 400, status=status)
    except Exception:
        pass


def install() -> None:
    """Wrap requests and httpx once. Safe to call more than once."""
    global _installed
    install_redaction()
    if _installed:
        return
    _installed = True
    try:
        import requests
        orig = requests.Session.send

        def send(self, request, **kw):
            block = guard.blocked(request.url, request.method)
            if block:
                raise blocked_error(requests.exceptions.RequestException, block)
            try:
                resp = orig(self, request, **kw)
            except Exception as exc:
                if not getattr(exc, "provider_cooldown", False):
                    guard.observe(request.url, request.method, exc=exc)
                    _observe(request.url, exc=exc)
                raise
            guard.observe(request.url, request.method, resp.status_code, resp.headers)
            _observe(request.url, resp.status_code)
            return resp
        requests.Session.send = send
    except Exception as exc:  # pragma: no cover
        logger.debug("data_health: requests hook skipped: %s", exc)
    try:
        import httpx
        for cls in (httpx.Client,):
            orig_h = cls.send

            def hsend(self, request, *a, _orig=orig_h, **kw):
                block = guard.blocked(request.url, request.method)
                if block:
                    raise blocked_error(httpx.RequestError, block)
                try:
                    resp = _orig(self, request, *a, **kw)
                except Exception as exc:
                    if not getattr(exc, "provider_cooldown", False):
                        guard.observe(request.url, request.method, exc=exc)
                        _observe(request.url, exc=exc)
                    raise
                guard.observe(request.url, request.method, resp.status_code, resp.headers)
                _observe(request.url, resp.status_code)
                return resp
            cls.send = hsend
    except Exception as exc:  # pragma: no cover
        logger.debug("data_health: httpx hook skipped: %s", exc)


    try:
        import urllib.request
        import urllib.error
        orig_u = urllib.request.urlopen

        def urlopen(url, data=None, *args, **kwargs):
            target = url.full_url if isinstance(url, urllib.request.Request) else url
            method = url.get_method() if isinstance(url, urllib.request.Request) else ("POST" if data is not None else "GET")
            if data is not None:
                method = "POST"  # never block a potential write
            block = guard.blocked(target, method)
            if block:
                raise blocked_error(urllib.error.URLError, block)
            try:
                resp = orig_u(url, data, *args, **kwargs)
            except urllib.error.HTTPError as exc:
                guard.observe(target, method, exc.code, exc.headers)
                _observe(target, exc.code)
                raise
            except Exception as exc:
                guard.observe(target, method, exc=exc)
                _observe(target, exc=exc)
                raise
            status = getattr(resp, "status", None)
            if status is not None:
                guard.observe(target, method, status, getattr(resp, "headers", None))
                _observe(target, status)
            return resp
        urllib.request.urlopen = urlopen
    except Exception as exc:  # pragma: no cover
        logger.debug("data_health: urllib hook skipped: %s", type(exc).__name__)


# ── storage ────────────────────────────────────────────────────────────────
_DDL = """
CREATE TABLE IF NOT EXISTS provider_status (
    provider TEXT PRIMARY KEY,
    last_ok DOUBLE PRECISION,
    last_fail DOUBLE PRECISION,
    last_error TEXT,
    ok_count INTEGER NOT NULL DEFAULT 0,
    fail_count INTEGER NOT NULL DEFAULT 0,
    rate_limited INTEGER NOT NULL DEFAULT 0,
    updated_at DOUBLE PRECISION NOT NULL
)
"""


def _ensure(conn) -> None:
    from database import ensure_schema
    ensure_schema(conn, "provider_status", ["provider_status"], lambda c: c.execute(_DDL))


def _flush(provider: str, s: dict) -> None:
    """Merge this worker's view into the shared row (latest times win, counts add)."""
    try:
        from database import get_db
        conn = get_db()
        try:
            _ensure(conn)
            row = conn.execute("SELECT * FROM provider_status WHERE provider = ?", (provider,)).fetchone()
            prev = dict(row) if row else {}
            last_ok = max(filter(None, [prev.get("last_ok"), s.get("last_ok")]), default=None)
            last_fail = max(filter(None, [prev.get("last_fail"), s.get("last_fail")]), default=None)
            err = s.get("last_error") if (s.get("last_fail") or 0) >= (prev.get("last_fail") or 0) else prev.get("last_error")
            vals = (last_ok, last_fail, err or "", s["ok_count"], s["fail_count"], s["rate_limited"], time.time())
            if row:
                conn.execute("UPDATE provider_status SET last_ok = ?, last_fail = ?, last_error = ?, "
                             "ok_count = ok_count + ?, fail_count = fail_count + ?, rate_limited = rate_limited + ?, "
                             "updated_at = ? WHERE provider = ?", (*vals, provider))
            else:
                conn.execute("INSERT INTO provider_status (last_ok, last_fail, last_error, ok_count, fail_count, "
                             "rate_limited, updated_at, provider) VALUES (?, ?, ?, ?, ?, ?, ?, ?)", (*vals, provider))
            conn.commit()
        finally:
            conn.close()
        with _lock:  # counts were added to the row; start this worker's counts over
            cur = _state.get(provider)
            if cur:
                cur["ok_count"] = max(0, cur["ok_count"] - s["ok_count"])
                cur["fail_count"] = max(0, cur["fail_count"] - s["fail_count"])
                cur["rate_limited"] = max(0, cur["rate_limited"] - s["rate_limited"])
    except Exception as exc:
        logger.debug("data_health flush %s: %s", provider, exc)


def classify(last_ok, last_fail, now: float | None = None) -> str:
    """ok · degraded (failing lately but succeeded recently) · down · stale · unused."""
    now = time.time() if now is None else now
    if not last_ok and not last_fail:
        return "unused"
    if last_fail and (not last_ok or last_fail > last_ok):
        return "degraded" if last_ok and now - last_ok < STALE_AFTER else "down"
    if last_ok and now - last_ok > STALE_AFTER:
        return "stale"
    return "ok"


def status(now: float | None = None) -> list[dict]:
    """Every known provider with its merged state (database + this worker)."""
    now = time.time() if now is None else now
    rows = {}
    try:
        from database import get_db
        conn = get_db()
        try:
            _ensure(conn)
            rows = {r["provider"]: dict(r) for r in conn.execute("SELECT * FROM provider_status").fetchall()}
        finally:
            conn.close()
    except Exception as exc:
        logger.debug("data_health status: %s", exc)
    with _lock:
        local = {k: dict(v) for k, v in _state.items()}
    out = []
    for _, key, label, feeds in PROVIDERS:
        db, mine = rows.get(key, {}), local.get(key, {})
        last_ok = max(filter(None, [db.get("last_ok"), mine.get("last_ok")]), default=None)
        last_fail = max(filter(None, [db.get("last_fail"), mine.get("last_fail")]), default=None)
        err = mine.get("last_error") if (mine.get("last_fail") or 0) >= (db.get("last_fail") or 0) else db.get("last_error")
        current = classify(last_ok, last_fail, now)
        if guard.provider_remaining(key) > 0 and current == "ok":
            current = "degraded"
        out.append({"key": key, "label": label, "feeds": feeds,
                    "state": current,
                    "last_ok": _iso(last_ok), "last_fail": _iso(last_fail),
                    "ok_ago": _ago(last_ok, now), "fail_ago": _ago(last_fail, now),
                    "last_error": redact(err or ""),
                    "ok_count": (db.get("ok_count") or 0) + (mine.get("ok_count") or 0),
                    "fail_count": (db.get("fail_count") or 0) + (mine.get("fail_count") or 0),
                    "rate_limited": (db.get("rate_limited") or 0) + (mine.get("rate_limited") or 0),
                    **guard.summary(key)})
    return out


def _iso(ts):
    return datetime.fromtimestamp(ts, timezone.utc).isoformat(timespec="seconds") if ts else None


def _ago(ts, now):
    if not ts:
        return None
    s = max(0, int(now - ts))
    if s < 90:
        return f"{s}s ago"
    if s < 5400:
        return f"{s // 60}m ago"
    if s < 172800:
        return f"{s // 3600}h ago"
    return f"{s // 86400}d ago"
