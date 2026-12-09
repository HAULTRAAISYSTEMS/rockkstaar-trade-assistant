"""Everything the app knows about one company, for the Live Research Terminal.

Filtering the feed to a ticker showed news headlines only. This gathers the
rest in one place: SEC filings (90 days, labelled in plain words), insider
buys and sells, the earnings calendar and last result, analyst ratings, and
the app's own report card. Each part is independent: one source failing
leaves the others.
"""
from __future__ import annotations

import json
import logging
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone

logger = logging.getLogger(__name__)

FILING_DAYS = 90
INSIDER_DAYS = 90
_TTL = 15 * 60
_CACHE: dict[str, tuple[float, dict]] = {}

FORM_LABELS = {
    "10-K": "Annual report", "10-K/A": "Annual report (amended)",
    "10-Q": "Quarterly report", "10-Q/A": "Quarterly report (amended)",
    "8-K": "Company update", "8-K/A": "Company update (amended)",
    "DEF 14A": "Proxy statement (annual meeting, pay)", "DEFA14A": "Proxy material",
    "S-1": "Registration (new shares)", "S-3": "Shelf registration (can sell shares)",
    "S-3ASR": "Shelf registration (can sell shares)", "S-8": "Shares for employee plans",
    "424B2": "Prospectus (offering)", "424B3": "Prospectus", "424B5": "Prospectus (offering)",
    "SC 13D": "Activist / 5%+ owner", "SC 13D/A": "Activist / 5%+ owner (update)",
    "SC 13G": "Large passive owner (5%+)", "SC 13G/A": "Large passive owner (update)",
    "SCHEDULE 13D": "Activist / 5%+ owner", "SCHEDULE 13G": "Large passive owner (5%+)",
    "SCHEDULE 13G/A": "Large passive owner (update)", "SCHEDULE 13D/A": "Activist / 5%+ owner (update)",
    "20-F": "Annual report (foreign)", "6-K": "Company update (foreign)", "40-F": "Annual report (Canada)",
    "11-K": "Employee plan report", "SD": "Conflict minerals report", "ARS": "Annual report to holders",
}
# 8-K items in plain words.
ITEM_LABELS = {
    "1.01": "Signed a major agreement", "1.02": "Ended a major agreement", "1.03": "Bankruptcy",
    "1.05": "Cybersecurity incident", "2.01": "Completed an acquisition or sale",
    "2.02": "Earnings results", "2.03": "Took on new debt", "2.05": "Restructuring / layoffs",
    "2.06": "Write-down", "3.01": "Listing problem", "3.02": "Sold unregistered shares",
    "4.01": "Changed auditor", "4.02": "Past results can't be relied on",
    "5.02": "Executive or director change", "5.03": "Changed bylaws", "5.07": "Shareholder vote results",
    "7.01": "Investor presentation / update", "8.01": "Other news", "9.01": "Exhibits",
}
# Insider forms are listed under insiders, not here.
_SKIP_FORMS = {"3", "4", "5", "3/A", "4/A", "5/A", "144", "FWP"}


def _filings(ticker: str, today: date | None = None, get=None) -> dict:
    import fundamentals_engine as fe
    cik, name = fe._edgar_cik(ticker)
    if not cik:
        return {"available": False, "reason": "not found at the SEC", "rows": []}
    get = get or fe._req_module.get
    resp = get(f"https://data.sec.gov/submissions/CIK{cik}.json", timeout=12, headers=fe._EDGAR_HEADERS)
    if getattr(resp, "status_code", 200) != 200:
        return {"available": False, "reason": f"SEC returned {resp.status_code}", "rows": []}
    return parse_filings(resp.json(), cik, today=today) | {"company": name}


def parse_filings(payload: dict, cik: str, today: date | None = None, days: int = FILING_DAYS) -> dict:
    today = today or date.today()
    floor = today - timedelta(days=days)
    recent = ((payload or {}).get("filings") or {}).get("recent") or {}
    col = lambda k: recent.get(k) or []
    forms, dates, accs, docs = col("form"), col("filingDate"), col("accessionNumber"), col("primaryDocument")
    items, descs = col("items"), col("primaryDocDescription")
    rows = []
    for i, form in enumerate(forms):
        try:
            filed = date.fromisoformat(str(dates[i])[:10])
        except (IndexError, ValueError):
            continue
        if filed < floor or filed > today or form in _SKIP_FORMS:
            continue
        acc = str(accs[i]) if i < len(accs) else ""
        doc = str(docs[i]) if i < len(docs) else ""
        url = (f"https://www.sec.gov/Archives/edgar/data/{int(cik)}/{acc.replace('-', '')}/{doc}"
               if acc and doc else "")
        codes = [c.strip() for c in str(items[i] if i < len(items) else "").split(",") if c.strip()]
        what = [ITEM_LABELS[c] for c in codes if c in ITEM_LABELS and c != "9.01"]
        label = FORM_LABELS.get(form) or (str(descs[i]) if i < len(descs) and descs[i] else form)
        if form.startswith("8-K") and what:
            label = "; ".join(what)
        rows.append({"form": form, "filed": filed.isoformat(), "label": label, "url": url,
                     "earnings": "2.02" in codes or form in ("10-Q", "10-K", "20-F")})
    rows.sort(key=lambda r: r["filed"], reverse=True)
    return {"available": True, "rows": rows[:25], "days": days}


def _insiders(ticker: str, today: date | None = None, conn=None) -> dict:
    from database import get_db
    import insider_feed
    today = today or date.today()
    owns = conn is None
    conn = conn or get_db()
    try:
        insider_feed.ensure_tables(conn)
        floor = (today - timedelta(days=INSIDER_DAYS)).isoformat()
        rows = [dict(r) for r in conn.execute(
            "SELECT side, owner, role, trade_date, shares, avg_price, value, planned_10b5_1, source_url "
            "FROM insider_trades WHERE ticker = ? AND trade_date >= ? ORDER BY trade_date DESC LIMIT 25",
            (ticker, floor)).fetchall()]
    finally:
        if owns:
            conn.close()
    buys = sum(r["value"] or 0 for r in rows if str(r["side"]).lower().startswith("b"))
    sells = sum(r["value"] or 0 for r in rows if str(r["side"]).lower().startswith("s"))
    return {"available": True, "rows": rows, "days": INSIDER_DAYS, "buy_value": buys, "sell_value": sells}


def _earnings(ticker: str, today: date | None = None, conn=None) -> dict:
    from database import get_db
    import earnings_scanner
    today = today or date.today()
    owns = conn is None
    conn = conn or get_db()
    try:
        earnings_scanner.ensure_tables(conn)
        nxt = conn.execute(
            "SELECT event_date, session, fiscal_quarter, fiscal_year, eps_est, rev_est FROM earnings_events "
            "WHERE ticker = ? AND event_date >= ? ORDER BY event_date ASC LIMIT 1",
            (ticker, today.isoformat())).fetchone()
        last = conn.execute(
            "SELECT fiscal_label, event_date, url, data FROM earnings_results "
            "WHERE ticker = ? ORDER BY COALESCE(event_date, filed, detected_at) DESC, "
            "verified DESC, detected_at DESC LIMIT 1",
            (ticker,)).fetchone()
    finally:
        if owns:
            conn.close()
    out = {"available": True, "next": dict(nxt) if nxt else None, "last": None}
    if last:
        last = dict(last)
        try:
            data = json.loads(last.pop("data") or "{}")
        except (TypeError, ValueError):
            data = {}
        last["summary"] = {k: data.get(k) for k in ("eps", "eps_est", "revenue", "rev_est", "headline") if data.get(k) is not None}
        out["last"] = last
    return out


def _analysts(ticker: str) -> dict:
    """Finnhub's monthly recommendation counts (free endpoint)."""
    import os
    import intel_engine
    key = os.environ.get("FINNHUB_API_KEY", "").strip()
    if not key or intel_engine._fh_is_rate_limited():
        return {"available": False, "reason": "rate-limited" if key else "no key"}
    with intel_engine._fh_urlopen(f"https://finnhub.io/api/v1/stock/recommendation?symbol={ticker}&token={key}", timeout=8) as r:
        rows = json.loads(r.read().decode() or "[]") or []
    if not rows:
        return {"available": False, "reason": "no ratings"}
    cur = rows[0]
    keys = ("strongBuy", "buy", "hold", "sell", "strongSell")
    counts = {k: int(cur.get(k) or 0) for k in keys}
    prev = rows[1] if len(rows) > 1 else None
    return {"available": True, "period": cur.get("period"), **counts,
            "total": sum(counts.values()),
            "prev": {k: int(prev.get(k) or 0) for k in keys} if prev else None}


def _report_card(ticker: str) -> dict:
    """The app's own grade, from the cached fundamentals only (no fetch)."""
    from database import get_fundamentals_cache
    from fundamentals_engine import SCORECARD_VERSION
    import report_card
    cached = get_fundamentals_cache(ticker)
    if not cached or cached.get("scorecard_version") != SCORECARD_VERSION:
        return {"available": False, "reason": "open the company page once to grade it"}
    card = report_card.build(cached)
    g = card.get("grade") or {}
    if not card.get("available") or not g.get("available"):
        return {"available": False, "reason": card.get("reason") or g.get("text") or "no grade"}
    return {"available": True, "grade": g.get("letter"), "label": g.get("label") or g.get("text"),
            "headline": card.get("headline"),
            "red_flags": [f.get("title") for f in (card.get("flags") or []) if f.get("title")][:3]}


def snapshot(ticker: str, today: date | None = None) -> dict:
    ticker = str(ticker or "").strip().upper()
    hit = _CACHE.get(ticker)
    if hit and time.time() - hit[0] < _TTL:
        return hit[1]
    parts = {"filings": lambda: _filings(ticker, today), "insiders": lambda: _insiders(ticker, today),
             "earnings": lambda: _earnings(ticker, today), "analysts": lambda: _analysts(ticker),
             "report_card": lambda: _report_card(ticker)}
    out = {"ticker": ticker, "as_of": datetime.now(timezone.utc).isoformat(timespec="seconds"),
           "thesis_url": f"/thesis?ticker={ticker}"}
    with ThreadPoolExecutor(max_workers=len(parts)) as ex:
        futs = {k: ex.submit(fn) for k, fn in parts.items()}
        for k, f in futs.items():
            try:
                out[k] = f.result(timeout=15)
            except Exception as exc:
                logger.info("snapshot %s for %s failed: %s", k, ticker, exc)
                out[k] = {"available": False, "reason": f"unavailable ({type(exc).__name__})"}
    out["company"] = (out.get("filings") or {}).get("company") or ticker
    if len(_CACHE) > 200:
        _CACHE.clear()
    _CACHE[ticker] = (time.time(), out)
    return out
