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
_CONTEXT_ONLY = {"reit": "operating_cash_margin", "biotech": "cash_burn_to_cash"}
_SPECIAL = _FINANCIAL | set(_CONTEXT_ONLY) | {"utility"}
_UNSUPPORTED = {"unsupported"}
_METRIC_LABELS = {
    "operating_margin": "Operating income / revenue",
    "end_equity_roe": "Net income / year-end equity (not average-equity ROE)",
    "operating_cash_margin": "Operating cash flow / revenue (not FFO or AFFO)",
    "cash_burn_to_cash": "Annual operating cash burn / year-end cash (not a forecast of runway)",
}
_FORMS = {"10-K", "20-F", "40-F"}


def _day(x):
    try:
        return date.fromisoformat(x)
    except (TypeError, ValueError):
        return None


def _numeric(x):
    return isinstance(x, (int, float)) and not isinstance(x, bool) and isfinite(x)


def observations(statement, ticker, cik, metric, today=None):
    """Validate exact annual input pairs and explicitly attributed prior balances."""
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
    if not all(_numeric(r.get("pct")) and r.get("namespace") == rows[0].get("namespace")
               and r.get("namespace") in ("us-gaap", "ifrs-full")
               and _numeric(r.get("numerator")) and _numeric(r.get("denominator"))
               and r["denominator"] > 0 for r in rows):
        return None
    def link(accession, filing_date, form):
        return {"url": f"https://www.sec.gov/Archives/edgar/data/{int(cik)}/{accession.replace('-', '')}/{accession}-index.htm",
                "label": f"{ticker} · {form} filed {filing_date}"}
    extra = {}
    for r in rows:
        start, finish = _day(r.get("start")), _day(r.get("end"))
        if not start or not finish or not 330 <= (finish-start).days <= 400:
            return None
        n = -r["numerator"] if metric == "cash_burn_to_cash" else r["numerator"]
        if abs(r["pct"] - 100*n/r["denominator"]) > 0.00001:
            return None
        other = r.get("balance_accession")
        if other and other != acc:
            old_date = _day(r.get("balance_filed"))
            old_form = str(r.get("balance_form") or "")
            if (not re.fullmatch(r"\d{10}-\d{2}-\d{6}", other) or not old_date
                    or not finish <= old_date < filed or old_form.removesuffix("/A") not in _FORMS):
                return None
            extra[other] = link(other, old_date, old_form)
    url = link(acc, filed, s["form"])["url"]
    return {"ticker": ticker, "cik": str(int(cik)), "filed": filed.isoformat(),
            "url": url, "label": f"{ticker} · {s['form']} filed {filed}",
            "periods": rows, "average_pct": round(mean(r["pct"] for r in rows), 2),
            "accounting_basis": rows[0]["namespace"], "additional_sources": list(extra.values())}


def compare(subject, candidates, metric, *, context_only=False, exact_sic=False):
    """Named sample, not an industry benchmark; no mixed fiscal windows or issuers."""
    peers, seen = [], {subject["cik"]}
    for candidate in candidates:
        if not candidate or candidate["cik"] in seen:
            continue
        if exact_sic and (not subject.get("sic") or candidate.get("sic") != subject["sic"]):
            continue
        if candidate["accounting_basis"] != subject["accounting_basis"]:
            continue
        if any(abs((_day(a["end"])-_day(b["end"])).days) > 183
               for a,b in zip(subject["periods"], candidate["periods"])):
            continue
        seen.add(candidate["cik"])
        peers.append(candidate)
    result = {"metric": metric, "metric_label": _METRIC_LABELS.get(metric, metric), "subject": subject, "peers": peers,
              "available": len(peers) >= 2 and not context_only,
              "comparison_available": len(peers) >= 2, "context_only": context_only,
              "method": "Mean of three fiscal-year ratios; same accounting namespace; fiscal ends within 183 days. "
                        + ("SEC SIC matched; " if exact_sic else "")
                        + "Vendor-nominated peers; not an industry benchmark."}
    if result["comparison_available"]:
        result["sample_median_pct"] = round(median(p["average_pct"] for p in peers), 2)
        result["spread_pp"] = round(subject["average_pct"] - result["sample_median_pct"], 2)
    else:
        result["reason"] = "Fewer than two distinct comparable SEC peers."
    if context_only:
        result["reason"] = ("Context only: this metric does not establish a durable moat; specialized evidence is required."
                            + (" Fewer than two distinct comparable SEC peers." if not result["comparison_available"] else ""))
    return result


def research(ticker, ctx):
    """Bound work to explicit moat research; reuse existing SEC and peer caches."""
    kind = ctx.get("industry_kind")
    metric = _CONTEXT_ONLY.get(kind, "end_equity_roe" if kind in _FINANCIAL else "operating_margin")
    exact_sic = kind in _SPECIAL
    if not kind or kind in _UNSUPPORTED:
        return {"available": False, "reason": "No supported like-for-like annual peer measure for this security type."}
    statement = ctx.get("annual_statement") or {}
    subject = observations(statement, ticker, ctx.get("issuer_cik"), metric) if statement.get("comparable_metrics_version") == 2 else None
    key = (ticker, (ctx.get("annual_statement") or {}).get("accession"), metric, kind, str(ctx.get("issuer_cik")))
    hit = _CACHE.get(key)
    if hit and time.monotonic() - hit[0] < (3600 if hit[1].get("comparison_available") else 300):
        return hit[1]
    if not _LOCK.acquire(blocking=False):
        return {"available": False, "reason": "Peer research is busy; retry later."}
    try:
        from peer_comparison import fetch_peer_tickers
        from thesis import fetch_peers
        from fundamentals_engine import fetch_fundamentals_edgar
        from filing_signals import fetch_filing_signals

        def sic_for(symbol, cik, profile=None):
            def valid(p):
                return (p.get("source") == "SEC submissions"
                        and str(p.get("cik") or "").lstrip("0") == str(cik or "").lstrip("0")
                        and bool(re.fullmatch(r"[0-9]{4}", str(p.get("sic") or ""))))
            p = profile or {}
            if not valid(p):
                p = (fetch_filing_signals(symbol) or {}).get("issuer_profile") or {}
            return str(p["sic"]) if valid(p) else None
        if not subject:
            raw = fetch_fundamentals_edgar(ticker) or {}
            if (raw.get("source") == "SEC" and raw.get("ticker") == ticker
                    and str(raw.get("cik") or "").lstrip("0") == str(ctx.get("issuer_cik") or "").lstrip("0")):
                subject = observations(raw.get("annual_statement"), ticker, raw.get("cik"), metric)
            if not subject:
                return {"available": False, "reason": "Three aligned annual SEC input pairs are unavailable for the issuer."}
        if exact_sic:
            subject["sic"] = sic_for(ticker, subject["cik"], ctx.get("issuer_profile"))
            if not subject["sic"]:
                return {"available": False, "reason": "SEC industry classification unavailable; cannot compare this specialized business.",
                        "metric": metric, "metric_label": _METRIC_LABELS[metric], "subject": subject, "peers": [], "context_only": kind in _CONTEXT_ONLY}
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
                    candidate = observations(raw.get("annual_statement"), symbol, raw.get("cik"), metric)
                    if candidate and exact_sic:
                        candidate["sic"] = sic_for(symbol, candidate["cik"])
                    peers.append(candidate)
            except Exception:
                continue
        result = compare(subject, peers, metric, context_only=kind in _CONTEXT_ONLY, exact_sic=exact_sic)
        if len(_CACHE) >= 64:
            _CACHE.pop(min(_CACHE, key=lambda k: _CACHE[k][0]), None)
        _CACHE[key] = (time.monotonic(), result)
        return result
    finally:
        _LOCK.release()
