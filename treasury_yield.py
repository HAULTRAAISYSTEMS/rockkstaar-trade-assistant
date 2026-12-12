"""10-year US Treasury yield from the Treasury's own daily par yield curve.

A no-key, official source used when the market-context feed (Yahoo ^TNX) is
unavailable, so a missing feed does not push every valuation onto the 4.25%
reference assumption. Cached in memory; never raises.
"""
from __future__ import annotations

import csv
import io
import logging
import threading
import time
from datetime import date, datetime

logger = logging.getLogger(__name__)

URL = ("https://home.treasury.gov/resource-center/data-chart-center/interest-rates/daily-treasury-rates.csv/"
       "{year}/all?type=daily_treasury_yield_curve&field_tdr_date_value={year}&page&_format=csv")
SOURCE = "10-year US Treasury par yield · U.S. Department of the Treasury"
TTL = 6 * 3600
FAIL_TTL = 15 * 60
_lock = threading.Lock()
_cache: dict = {"at": 0.0, "value": None, "ttl": 0}


def parse(text: str) -> dict | None:
    """Latest 10-year point in a Treasury daily yield-curve CSV."""
    rows = list(csv.DictReader(io.StringIO(text or "")))
    best = None
    for r in rows:
        col = next((k for k in r if k and k.strip().lower() in ("10 yr", "10 yr.", "10yr")), None)
        raw_date = (r.get("Date") or "").strip()
        try:
            d = datetime.strptime(raw_date, "%m/%d/%Y").date()
            pct = float((r.get(col) or "").strip()) if col else None
        except (TypeError, ValueError):
            continue
        if pct is None or not 0.1 <= pct <= 15:
            continue
        if best is None or d > best[0]:
            best = (d, pct)
    if not best:
        return None
    return {"rate": best[1] / 100, "as_of": best[0].isoformat(), "source": SOURCE}


def _fetch(year: int, get) -> dict | None:
    resp = get(URL.format(year=year), timeout=10, headers={"User-Agent": "Tradestaar-Elite/1.0"})
    if getattr(resp, "status_code", 200) != 200:
        return None
    return parse(resp.text)


def _default_get():
    import requests
    return requests.get


def ten_year(*, today: date | None = None, get=None) -> dict | None:
    now = time.time()
    with _lock:
        if now - _cache["at"] < _cache["ttl"]:
            return _cache["value"]
    today = today or date.today()
    value = None
    try:
        get = get or _default_get()
        value = _fetch(today.year, get)
        if value is None and today.month == 1:          # early January: the new year's file may be empty
            value = _fetch(today.year - 1, get)
    except Exception as exc:
        logger.info("Treasury yield fetch failed: %s", exc)
    with _lock:
        _cache.update(at=now, value=value, ttl=TTL if value else FAIL_TTL)
    return value


def reset_cache():
    with _lock:
        _cache.update(at=0.0, value=None, ttl=0)
