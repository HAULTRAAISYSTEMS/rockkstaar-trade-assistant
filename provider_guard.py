"""Instance-shared circuit cooldowns for read-only market data HTTP calls.

No credentials, response bodies or raw URLs are retained. Cooldowns never
turn failures into successful data; callers can use their existing fallbacks.
"""
from dataclasses import dataclass
from datetime import timezone
from email.utils import parsedate_to_datetime
import hashlib
import math
import os
import sqlite3
import tempfile
from contextlib import closing
import threading
import time
from urllib.parse import parse_qs, urlsplit

_HOSTS = {
    "finnhub.io": "finnhub", "api.finnhub.io": "finnhub",
    "api.polygon.io": "polygon", "financialmodelingprep.com": "fmp",
    "www.financialmodelingprep.com": "fmp",
    "query1.finance.yahoo.com": "yahoo", "query2.finance.yahoo.com": "yahoo",
    "api.nasdaq.com": "nasdaq",
    "data.alpaca.markets": "alpaca",
}


def _scope(url, method):
    if str(method).upper() not in ("GET", "HEAD"):
        return None
    try:
        parsed = urlsplit(str(url))
        provider = _HOSTS.get(parsed.hostname)
        if not provider or parsed.scheme not in ("https", "http"):
            return None
        # FMP entitlements may differ by endpoint and ticker. Hash the path
        # and only the symbol parameter; never retain arbitrary query values.
        path = parsed.path.rstrip("/")
        if provider == "fmp":
            symbol = parse_qs(parsed.query).get("symbol", [""])[0]
            path += "|" + symbol.upper()
        if provider == "finnhub" and "/calendar/" not in path:
            path += "|" + parse_qs(parsed.query).get("symbol", [""])[0].upper()
        if provider == "alpaca":
            path += "|" + parse_qs(parsed.query).get("feed", [""])[0].lower()
        if provider == "yahoo":
            # quoteSummary includes a ticker suffix; the auth failure is
            # endpoint-specific and must not disable chart requests.
            path = "/quoteSummary" if "/quoteSummary/" in path else path
        key = hashlib.sha256(path.encode()).hexdigest()
        return provider, key
    except (ValueError, UnicodeError):
        return None


def _retry_after(headers, wall, default):
    try:
        value = next((v for k, v in (headers or {}).items()
                      if str(k).lower() == "retry-after"), None)
        if value is None:
            return default
        try:
            seconds = float(value)
        except (ValueError, TypeError):
            date = parsedate_to_datetime(value)
            if date.tzinfo is None:
                date = date.replace(tzinfo=timezone.utc)
            seconds = date.timestamp() - wall()
        if math.isfinite(seconds):
            return min(86400, max(1, seconds))
    except (ValueError, TypeError, OverflowError):
        pass
    return default


def _is_timeout(exc):
    for e in (exc, getattr(exc, "reason", None), getattr(exc, "__cause__", None)):
        if isinstance(e, TimeoutError) or type(e).__name__ in (
            "Timeout", "ReadTimeout", "ConnectTimeout", "TimeoutException"
        ):
            return True
    return False


@dataclass(frozen=True)
class Cooldown:
    status: int | None
    reason: str
    until: float


class SharedCooldowns:
    """Small instance-local SQLite store shared by Gunicorn workers.

    Contains only provider names, hashed endpoint scopes, status and expiry.
    No network or database dependency; on lock/disk failure fall back to the
    process-local breaker. Monotonic timestamps are shared by same-host workers.
    """
    def __init__(self, path):
        self.path = path
        with closing(self._connect()) as con:
            con.execute("CREATE TABLE IF NOT EXISTS cooldown (provider TEXT, scope TEXT, status INTEGER, reason TEXT, until REAL, PRIMARY KEY(provider, scope))")
            con.commit()

    def _connect(self):
        return sqlite3.connect(self.path, timeout=.1)

    def put(self, provider, key, block, now):
        try:
            with closing(self._connect()) as con, con:
                con.execute("DELETE FROM cooldown WHERE until <= ?", (now,))
                con.execute("INSERT INTO cooldown VALUES (?, ?, ?, ?, ?) ON CONFLICT(provider, scope) DO UPDATE SET status=excluded.status, reason=excluded.reason, until=excluded.until WHERE excluded.until > cooldown.until",
                            (provider, key, block.status, block.reason, block.until))
                con.execute("DELETE FROM cooldown WHERE rowid IN (SELECT rowid FROM cooldown ORDER BY until DESC LIMIT -1 OFFSET 2048)")
        except sqlite3.Error:
            pass

    def blocks(self, provider, now, key=None):
        try:
            with closing(self._connect()) as con:
                if key is None:
                    rows = con.execute("SELECT scope, status, reason, until FROM cooldown WHERE provider=? AND until>?", (provider, now))
                else:
                    rows = con.execute("SELECT scope, status, reason, until FROM cooldown WHERE provider=? AND until>? AND scope IN ('*', ?)", (provider, now, key))
                return {scope: Cooldown(status, reason, until) for scope, status, reason, until in rows}
        except sqlite3.Error:
            return {}


def _instance_store():
    if not os.environ.get("RENDER"):
        return None
    try:
        # Per service/instance on its ephemeral filesystem; private directory.
        instance = os.environ.get("RENDER_INSTANCE_ID") or os.environ.get("RENDER_SERVICE_ID") or "web"
        suffix = hashlib.sha256(instance.encode()).hexdigest()[:16]
        directory = os.path.join(tempfile.gettempdir(), f"tradestaar-cooldowns-{os.getuid()}-{suffix}")
        os.makedirs(directory, mode=0o700, exist_ok=True)
        return SharedCooldowns(os.path.join(directory, "cooldowns.sqlite3"))
    except (OSError, sqlite3.Error):
        return None


class ProviderGuard:
    def __init__(self, clock=time.monotonic, wall=time.time, shared=None):
        self.clock, self.wall = clock, wall
        self.lock = threading.Lock()
        self.shared = shared
        self.active = {}
        self.suppressed = {}
        self.strikes = {}

    def _rate_limit_wait(self, provider):
        """Seconds to stand down after a 429 that names no wait time.

        Finnhub's free plan limits calls per minute, so one burst should cost about a minute, not half an hour
        (a half-hour block blanked every price, market cap and profile at once). Repeated 429s inside ten
        minutes double the wait up to the old half hour, so a genuine quota problem still backs off hard.
        """
        base = 65 if provider == "finnhub" else 120
        now = self.clock()
        with self.lock:
            count, last = self.strikes.get(provider, (0, -1e9))
            count = count + 1 if now - last < 600 else 1
            self.strikes[provider] = (count, now)
        return min(1800, base * 2 ** (count - 1))

    def observe(self, url, method, status=None, headers=None, exc=None):
        scope = _scope(url, method)
        if not scope:
            return
        provider, key = scope
        if status == 429:
            key = "*"
            duration = _retry_after(headers, self.wall, self._rate_limit_wait(provider))
            reason = "HTTP 429"
        elif provider in ("fmp", "finnhub") and status in (401, 402, 403):
            duration, reason = 600, f"HTTP {status}"
        elif provider == "yahoo" and status == 401:
            duration, reason = 120, "HTTP 401"
        elif provider == "nasdaq" and _is_timeout(exc):
            duration, reason = 60, "Timeout"
        elif status in (500, 502, 503, 504):
            duration, reason = _retry_after(headers, self.wall, 30), f"HTTP {status}"
        elif _is_timeout(exc):
            duration, reason = 15, "Timeout"
        else:
            return
        now = self.clock()
        with self.lock:
            self.active = {k: v for k, v in self.active.items() if v.until > now}
            slot = (provider, key)
            old = self.active.get(slot)
            if old is None or old.until < now + duration:
                if len(self.active) >= 2048 and slot not in self.active:
                    del self.active[min(self.active, key=lambda k: self.active[k].until)]
                self.active[slot] = Cooldown(status, reason, now + duration)
            block = self.active[slot]
        if self.shared:
            self.shared.put(provider, key, block, now)

    def blocked(self, url, method):
        scope = _scope(url, method)
        if not scope:
            return None
        provider, key = scope
        now = self.clock()
        remote = self.shared.blocks(provider, now, key) if self.shared else {}
        with self.lock:
            for slot in ((provider, "*"), (provider, key)):
                shared_block = remote.get(slot[1])
                if shared_block and (slot not in self.active or self.active[slot].until < shared_block.until):
                    if len(self.active) >= 2048 and slot not in self.active:
                        del self.active[min(self.active, key=lambda k: self.active[k].until)]
                    self.active[slot] = shared_block
                block = self.active.get(slot)
                if block and block.until > now:
                    self.suppressed[provider] = self.suppressed.get(provider, 0) + 1
                    return block
                if block:
                    del self.active[slot]
        return None

    def provider_remaining(self, provider):
        now = self.clock()
        shared = self.shared.blocks(provider, now, "*").get("*") if self.shared else None
        with self.lock:
            block = self.active.get((provider, "*"))
            return max(0, (block.until if block else 0) - now, (shared.until if shared else 0) - now)

    def summary(self, provider):
        now = self.clock()
        merged = self.shared.blocks(provider, now) if self.shared else {}
        with self.lock:
            for (p, k), v in self.active.items():
                if p == provider and v.until > now and (k not in merged or merged[k].until < v.until):
                    merged[k] = v
            blocks = list(merged.values())
            return {
                "active_cooldowns": len(blocks),
                "cooldown_seconds": math.ceil(max((v.until - now for v in blocks), default=0)),
                "cooldown_reasons": sorted({v.reason for v in blocks}),
                "suppressed_calls": self.suppressed.get(provider, 0),
            }


def blocked_error(error_cls, block):
    exc = error_cls("Market data provider cooldown: " + block.reason + "; request skipped")
    exc.provider_cooldown = True
    exc.provider_status = block.status
    return exc


guard = ProviderGuard(shared=_instance_store())
