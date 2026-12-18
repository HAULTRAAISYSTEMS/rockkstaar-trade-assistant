"""Independent annual peer evidence for research jobs, never a trading signal."""
from datetime import date
from math import isfinite
from statistics import mean, median
import re
import threading
import time

_LOCK = threading.Lock()
_CACHE = {}
_MAX_CANDIDATES = 3
_FINANCIAL = {"bank", "capital_markets", "insurer"}
_UNSUPPORTED = {"reit", "biotech", "unsupported"}
_FORMS = {"10-K", "20-F", "40-F"}


def _day(x):
    try:
        return date.fromisoformat(x)
    except (TypeError, ValueError):
        return None


def _numeric(x):
    return isinstance(x, (int, float)) and not isinstance(x, bool) and isfinite(x)


def observations(statement, ticker, cik, metric, today=None):
    """Require exact SEC annual input pairs from one accession and namespace."""
    today = today or date.today()
    s = statement or {}
    acc, filed, end = s.get("accession"), _day(s.get("filed")), _day(s.get("period_end"))
    if (not re.fullmatch(r"\d{10}-\d{2}-\d{6}", str(acc or ""))
            or not str(cik or "").isdigit() or not int(cik)
            or str(s.get("form") or "").removesuffix("/A") not in _FORMS
            or not filed or not end or not end <= filed <= today
            or (today - end).days > 550):
        return None
    rows = (s.get("comparable_metrics") or {}).get(metric) or []
    if len(rows) != 3:
        return None
    ends = [_day(r.get("end")) for r in rows]
    if (not all(ends) or ends[0] != end
            or any(not 330 <= (a-b).days <= 400 for a,b in zip(ends, ends[1:]))):
        return None
    if not all(_numeric(r.get("pct")) for r in rows):
        return None
    url = f"https://www.sec.gov/Archives/edgar/data/{int(cik)}/{acc.replace('-', '')}/{acc}-index.htm"
    return {"ticker": ticker, "cik": str(int(cik)), "filed": filed.isoformat(),
            "url": url, "label": f"{ticker} · {s['form']} filed {filed}",
            "periods": rows, "average_pct": round(mean(r["pct"] for r in rows), 2),
            "accounting_basis": rows[0]["namespace"]}


def compare(subject, candidates, metric):
    """Named sample, not an industry benchmark; no mixed fiscal windows or issuers."""
    peers, seen = [], {subject["cik"]}
    for candidate in candidates:
        if not candidate or candidate["cik"] in seen:
            continue
        if candidate["accounting_basis"] != subject["accounting_basis"]:
            continue
        if any(abs((_day(a["end"])-_day(b["end"])).days) > 183
               for a,b in zip(subject["periods"], candidate["periods"])):
            continue
        seen.add(candidate["cik"])
        peers.append(candidate)
    result = {"metric": metric, "subject": subject, "peers": peers,
              "available": len(peers) >= 2,
              "method": "Mean of three fiscal-year ratios; same accounting namespace; fiscal ends within 183 days. Vendor-nominated peers; not an industry benchmark."}
    if result["available"]:
        result["sample_median_pct"] = round(median(p["average_pct"] for p in peers), 2)
        result["spread_pp"] = round(subject["average_pct"] - result["sample_median_pct"], 2)
    else:
        result["reason"] = "Fewer than two distinct comparable SEC peers."
    return result


def research(ticker, ctx):
    """Bound work to explicit moat research; reuse existing SEC and peer caches."""
    kind = ctx.get("industry_kind")
    metric = "end_equity_roe" if kind in _FINANCIAL else "operating_margin"
    if not kind or kind in _UNSUPPORTED:
        return {"available": False, "reason": "No supported like-for-like annual peer measure for this security type."}
    subject = observations(ctx.get("annual_statement"), ticker, ctx.get("issuer_cik"), metric)
    key = (ticker, (ctx.get("annual_statement") or {}).get("accession"), metric, str(ctx.get("issuer_cik")))
    hit = _CACHE.get(key)
    if hit and time.monotonic() - hit[0] < (3600 if hit[1]["available"] else 300):
        return hit[1]
    if not _LOCK.acquire(blocking=False):
        return {"available": False, "reason": "Peer research is busy; retry later."}
    try:
        from peer_comparison import fetch_peer_tickers
        from thesis import fetch_peers
        from fundamentals_engine import fetch_fundamentals_edgar
        if not subject:
            raw = fetch_fundamentals_edgar(ticker) or {}
            if (raw.get("source") == "SEC" and raw.get("ticker") == ticker
                    and str(raw.get("cik") or "").lstrip("0") == str(ctx.get("issuer_cik") or "").lstrip("0")):
                subject = observations(raw.get("annual_statement"), ticker, raw.get("cik"), metric)
            if not subject:
                return {"available": False, "reason": "Three aligned annual SEC input pairs are unavailable for the issuer."}
        try:
            symbols = fetch_peer_tickers(ticker, limit=_MAX_CANDIDATES)
        except Exception:
            symbols = []
        if not symbols:
            try:
                symbols = fetch_peers(ticker, limit=_MAX_CANDIDATES)
            except Exception:
                symbols = []
        peers = []
        for symbol in list(dict.fromkeys(symbols))[:_MAX_CANDIDATES]:
            if not isinstance(symbol, str) or not re.fullmatch(r"[A-Z0-9][A-Z0-9.-]{0,11}", symbol) or symbol == ticker:
                continue
            try:
                raw = fetch_fundamentals_edgar(symbol) or {}
                if raw.get("source") == "SEC" and raw.get("ticker") == symbol:
                    peers.append(observations(raw.get("annual_statement"), symbol, raw.get("cik"), metric))
            except Exception:
                continue
        result = compare(subject, peers, metric)
        if len(_CACHE) >= 64:
            _CACHE.pop(min(_CACHE, key=lambda k: _CACHE[k][0]), None)
        _CACHE[key] = (time.monotonic(), result)
        return result
    finally:
        _LOCK.release()
