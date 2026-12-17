"""Process-local circuit cooldowns for read-only market data HTTP calls.

No credentials, response bodies or raw URLs are retained. Cooldowns never
turn failures into successful data; callers can use their existing fallbacks.
"""
from dataclasses import dataclass
from datetime import timezone
from email.utils import parsedate_to_datetime
import hashlib
import math
import threading
import time
from urllib.parse import parse_qs, urlsplit

_HOSTS = {
    "finnhub.io": "finnhub", "api.finnhub.io": "finnhub",
    "api.polygon.io": "polygon", "financialmodelingprep.com": "fmp",
    "www.financialmodelingprep.com": "fmp",
    "query1.finance.yahoo.com": "yahoo", "query2.finance.yahoo.com": "yahoo",
    "api.nasdaq.com": "nasdaq",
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


class ProviderGuard:
    def __init__(self, clock=time.monotonic, wall=time.time):
        self.clock, self.wall = clock, wall
        self.lock = threading.Lock()
        self.active = {}
        self.suppressed = {}

    def observe(self, url, method, status=None, headers=None, exc=None):
        scope = _scope(url, method)
        if not scope:
            return
        provider, key = scope
        if status == 429:
            key = "*"
            duration = _retry_after(headers, self.wall, 1800 if provider == "finnhub" else 120)
            reason = "HTTP 429"
        elif provider == "fmp" and status in (401, 402, 403):
            duration, reason = 600, f"HTTP {status}"
        elif provider == "yahoo" and status == 401:
            duration, reason = 120, "HTTP 401"
        elif provider == "nasdaq" and _is_timeout(exc):
            duration, reason = 60, "Timeout"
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

    def blocked(self, url, method):
        scope = _scope(url, method)
        if not scope:
            return None
        provider, key = scope
        now = self.clock()
        with self.lock:
            for slot in ((provider, "*"), (provider, key)):
                block = self.active.get(slot)
                if block and block.until > now:
                    self.suppressed[provider] = self.suppressed.get(provider, 0) + 1
                    return block
                if block:
                    del self.active[slot]
        return None

    def provider_remaining(self, provider):
        with self.lock:
            block = self.active.get((provider, "*"))
            return max(0, block.until - self.clock()) if block else 0

    def summary(self, provider):
        now = self.clock()
        with self.lock:
            blocks = [v for (p, _), v in self.active.items()
                      if p == provider and v.until > now]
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


guard = ProviderGuard()
