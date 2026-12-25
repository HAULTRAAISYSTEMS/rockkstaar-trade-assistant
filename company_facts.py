"""Company facts from the SEC's own record of the filer: exchange, headquarters,
fiscal year end, SEC industry description.

Only what the SEC states is shown. A US state code is spelled out; a foreign
code the SEC uses for the address or incorporation is not guessed at, so that
fact is simply left out. Never raises: a failure returns {"available": False}.
"""
from __future__ import annotations

import logging
import time

logger = logging.getLogger(__name__)

TTL = 24 * 3600
_CACHE: dict[str, tuple[float, dict]] = {}

US_STATES = {
    "AL": "Alabama", "AK": "Alaska", "AZ": "Arizona", "AR": "Arkansas", "CA": "California", "CO": "Colorado",
    "CT": "Connecticut", "DE": "Delaware", "DC": "District of Columbia", "FL": "Florida", "GA": "Georgia",
    "HI": "Hawaii", "ID": "Idaho", "IL": "Illinois", "IN": "Indiana", "IA": "Iowa", "KS": "Kansas",
    "KY": "Kentucky", "LA": "Louisiana", "ME": "Maine", "MD": "Maryland", "MA": "Massachusetts",
    "MI": "Michigan", "MN": "Minnesota", "MS": "Mississippi", "MO": "Missouri", "MT": "Montana",
    "NE": "Nebraska", "NV": "Nevada", "NH": "New Hampshire", "NJ": "New Jersey", "NM": "New Mexico",
    "NY": "New York", "NC": "North Carolina", "ND": "North Dakota", "OH": "Ohio", "OK": "Oklahoma",
    "OR": "Oregon", "PA": "Pennsylvania", "RI": "Rhode Island", "SC": "South Carolina", "SD": "South Dakota",
    "TN": "Tennessee", "TX": "Texas", "UT": "Utah", "VT": "Vermont", "VA": "Virginia", "WA": "Washington",
    "WV": "West Virginia", "WI": "Wisconsin", "WY": "Wyoming",
}
_MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]


def _fiscal_year_end(raw) -> str | None:
    """'1231' -> 'Dec 31'. None when the SEC value is not a real month and day."""
    s = str(raw or "").strip()
    if len(s) != 4 or not s.isdigit():
        return None
    month, day = int(s[:2]), int(s[2:])
    if not 1 <= month <= 12 or not 1 <= day <= 31:
        return None
    return f"{_MONTHS[month - 1]} {day}"


def _city(raw) -> str | None:
    text = " ".join(str(raw or "").split())
    return text.title() if text else None


def parse(submissions: dict, ticker: str) -> dict:
    """Facts from an SEC submissions record."""
    sub = submissions if isinstance(submissions, dict) else {}
    t = (ticker or "").upper()
    tickers = [str(x).upper() for x in (sub.get("tickers") or [])]
    exchanges = sub.get("exchanges") or []
    exchange = None
    if t in tickers and tickers.index(t) < len(exchanges):
        exchange = exchanges[tickers.index(t)] or None
    elif len(exchanges) == 1:
        exchange = exchanges[0] or None
    biz = ((sub.get("addresses") or {}).get("business") or {})
    state = US_STATES.get(str(biz.get("stateOrCountry") or "").upper())
    city = _city(biz.get("city"))
    hq = f"{city}, {state}" if city and state else None
    incorporated = US_STATES.get(str(sub.get("stateOfIncorporation") or "").upper())
    facts = {
        "exchange": str(exchange) if exchange else None,
        "headquarters": hq,
        "incorporated": incorporated,
        "fiscal_year_end": _fiscal_year_end(sub.get("fiscalYearEnd")),
        "sec_industry": (str(sub.get("sicDescription")).strip().title() if sub.get("sicDescription") else None),
    }
    if sub.get("cik"):
        facts["source"] = f"https://www.sec.gov/cgi-bin/browse-edgar?action=getcompany&CIK={int(sub['cik']):010d}"
    facts["available"] = any(facts[k] for k in ("exchange", "headquarters", "incorporated", "fiscal_year_end", "sec_industry"))
    return facts


def fetch(ticker: str) -> dict:
    t = (ticker or "").upper().strip()
    hit = _CACHE.get(t)
    if hit and time.time() - hit[0] < TTL:
        return dict(hit[1])
    try:
        import fundamentals_engine as fe
        cik, _name = fe._edgar_cik(t)
        if not cik:
            return {"available": False}
        resp = fe._req_module.get(f"https://data.sec.gov/submissions/CIK{cik}.json", timeout=8, headers=fe._EDGAR_HEADERS)
        if resp.status_code != 200:
            return {"available": False}
        facts = parse(resp.json(), t)
    except Exception as exc:
        logger.debug("company facts %s: %s", t, exc)
        return {"available": False}
    _CACHE[t] = (time.time(), facts)
    return dict(facts)


def clear_cache() -> None:
    _CACHE.clear()
