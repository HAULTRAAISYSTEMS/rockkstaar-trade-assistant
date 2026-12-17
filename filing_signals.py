"""Disclosure categories from the SEC submissions index, with source links.

An item code establishes a disclosure category, not the underlying cause or
whether it remains unresolved. Broad categories must not be turned into a
claim of default, executive departure, or misconduct without reading the filing.
Coverage is limited to the returned index and is reported explicitly.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta

# 8-K item code -> (label, why it matters, severity)
# https://www.sec.gov/files/form8-k.pdf
ITEM_SIGNALS: dict[str, tuple[str, str, str]] = {
    "4.02": ("Non-reliance on financial statements or audit report",
             "This item covers non-reliance on previously issued financial statements or an audit report. Read the filing for the affected periods and any subsequent correction.", "critical"),
    "1.03": ("Bankruptcy or receivership",
             "Filed under Chapter 11 or 7, or entered receivership.", "critical"),
    "3.01": ("Delisting or listing-standard notice",
             "The exchange has told the company it no longer meets listing "
             "standards, or it has moved to delist.", "critical"),
    "4.01": ("Auditor changed",
             "A new accounting firm signs the numbers. Sometimes routine, "
             "sometimes a disagreement the outgoing auditor had to disclose.",
             "high"),
    "5.02": ("Leadership or compensation disclosure",
             "This item covers departures, appointments, elections, and compensation arrangements. The item code does not identify which occurred or establish a governance problem.", "info"),
    "2.06": ("Material impairment disclosure",
             "This item reports a conclusion that a material impairment charge is required. Read the filing for the assets, amount, and timing.", "high"),
    "1.02": ("Material agreement terminated",
             "A contract the company had called material has ended.", "medium"),
    "2.04": ("Financial obligation trigger disclosure",
             "This item covers events that accelerate or increase a financial obligation. It can include a repayment or refinancing; the code alone does not establish a default or covenant breach.", "review"),
}

# Forms that are themselves the signal.
FORM_SIGNALS: dict[str, tuple[str, str, str]] = {
    "NT 10-K": ("Annual report delay notification",
                "The company filed a notice of inability to file on time. Check the notice and subsequent filing; this does not establish that an extension deadline was missed.",
                "high"),
    "NT 10-Q": ("Quarterly report delay notification",
                "The company filed a notice of inability to file on time. Check the notice and subsequent filing for resolution.",
                "medium"),
}

SEVERITY_RANK = {"critical": 0, "high": 1, "medium": 2, "review": 3, "info": 4}
DEFAULT_LOOKBACK_DAYS = 1095          # three years


def _as_date(value) -> date | None:
    try:
        return datetime.strptime(str(value)[:10], "%Y-%m-%d").date()
    except (TypeError, ValueError):
        return None


def _rows(recent: dict) -> list[dict]:
    """Turn SEC's parallel arrays into rows.

    filings.recent is column-oriented — every field is its own array and the
    index ties them together. Zipping by the shortest array means a feed that
    omits a column produces no rows at all rather than rows whose form and date
    belong to different filings.
    """
    forms = recent.get("form") or []
    dates = recent.get("filingDate") or []
    items = recent.get("items") or []
    accns = recent.get("accessionNumber") or []
    docs = recent.get("primaryDocument") or []
    if not forms or not dates:
        return []
    n = min(len(forms), len(dates))
    out = []
    for i in range(n):
        out.append({
            "form": str(forms[i] or "").strip(),
            "size": (recent.get("size") or [])[i] if i < len(recent.get("size") or []) else 0,
            "filed": str(dates[i] or "")[:10],
            "items": str(items[i] or "") if i < len(items) else "",
            "accn": str(accns[i] or "") if i < len(accns) else "",
            "doc": str(docs[i] or "") if i < len(docs) else "",
            "report_date": str((recent.get("reportDate") or [])[i] or "")[:10]
                           if i < len(recent.get("reportDate") or []) else "",
        })
    return out


def _filing_url(cik: str, accn: str, doc: str) -> str:
    if not (cik and accn):
        return ""
    bare = accn.replace("-", "")
    base = f"https://www.sec.gov/Archives/edgar/data/{str(cik).lstrip('0')}/{bare}"
    return f"{base}/{doc}" if doc else f"{base}/{accn}-index.htm"


PERIODIC = ("10-K", "10-Q", "20-F", "40-F", "10-K/A", "10-Q/A")


def _mark_resolved(signals: list[dict], rows: list[dict], today: date) -> None:
    """Mark compliance events the company has since put right.

    A late-filing notice (NT 10-K / NT 10-Q) is resolved once the company files
    a periodic report after it. An exchange listing-standard notice (8-K 3.01)
    is resolved when the company is still listed and filing on schedule well
    after it: two or more periodic reports, at least six months later. An
    auditor change over a year old is history. Restatements and bankruptcy are
    never marked resolved here.
    """
    periodic = sorted(d for d in (_as_date(r["filed"]) for r in rows if r["form"] in PERIODIC) if d)
    for sig in signals:
        filed = _as_date(sig.get("date"))
        if not filed:
            continue
        after = [d for d in periodic if d > filed]
        resolved_on, why = None, None
        if sig.get("form", "").startswith("NT ") and after:
            resolved_on, why = after[0], "the report was filed afterwards"
        elif sig.get("item") == "3.01" and len(after) >= 2 and (today - filed).days >= 180:
            resolved_on, why = after[1], "the company has kept filing on schedule and is still listed"
        elif sig.get("item") == "4.01" and (today - filed).days >= 365:
            resolved_on, why = filed, "the change was over a year ago"
        if resolved_on:
            sig["resolved"] = {"on": resolved_on.isoformat(), "why": why}


def extract_signals(submissions: dict, *, cik: str = "",
                    lookback_days: int = DEFAULT_LOOKBACK_DAYS,
                    today: date | None = None) -> dict:
    """Signals from an SEC submissions payload.

    Returns ``available`` False when the feed carries no item codes at all, so
    the page can say it could not look rather than implying a clean record.
    """
    today = today or date.today()
    floor = today - timedelta(days=lookback_days)
    recent = ((submissions or {}).get("filings") or {}).get("recent") or {}
    rows = _rows(recent)
    if not rows:
        return {"available": False, "reason": "no filing index returned",
                "signals": [], "lookback_days": lookback_days}

    window_rows = [r for r in rows if _as_date(r["filed"]) and floor <= _as_date(r["filed"]) <= today]
    saw_items_column = any(r["items"] for r in window_rows if r["form"] in ("8-K", "8-K/A"))
    # A full parallel items column is meaningful when there are no 8-Ks.
    if not any(r["form"] in ("8-K", "8-K/A") for r in window_rows):
        saw_items_column = len(recent.get("items") or []) >= len(recent.get("form") or [])
    signals = []
    for row in rows:
        filed = _as_date(row["filed"])
        if not filed or filed < floor or filed > today:
            continue
        found: list[tuple[str, str, str, str]] = []
        if row["form"] in FORM_SIGNALS:
            label, why, sev = FORM_SIGNALS[row["form"]]
            found.append(("", label, why, sev))
        codes = row["items"].split(",") if row["form"] in ("8-K", "8-K/A") else []
        for code in [c.strip() for c in codes if c.strip()]:
            if code in ITEM_SIGNALS:
                label, why, sev = ITEM_SIGNALS[code]
                found.append((code, label, why, sev))
        for code, label, why, sev in found:
            signals.append({
                "date": row["filed"], "form": row["form"], "item": code,
                "label": label, "why": why, "severity": sev,
                "url": _filing_url(cik, row["accn"], row["doc"]),
            })

    _mark_resolved(signals, rows, today)
    signals.sort(key=lambda s: (SEVERITY_RANK.get(s["severity"], 9),
                                s["date"]), reverse=False)
    signals.sort(key=lambda s: s["date"], reverse=True)
    signals.sort(key=lambda s: SEVERITY_RANK.get(s["severity"], 9))
    financials = sorted([r for r in window_rows if r["form"] in ("10-K", "10-Q", "20-F", "40-F")],
                        key=lambda r: (r["report_date"], r["filed"]), reverse=True)
    latest = financials[0] if financials else None
    oldest = min((_as_date(r["filed"]) for r in rows if _as_date(r["filed"])), default=today)
    recent_filings = sorted([r for r in window_rows if r["form"] in ("10-K", "10-Q", "20-F", "40-F", "8-K", "6-K")],
                            key=lambda r: r["filed"], reverse=True)[:8]
    # A company that registered to list (F-1 / S-1) but has not filed an
    # annual report yet: its statements aren't in the SEC's structured data,
    # so most of the scorecard can't be computed until the first 10-K / 20-F.
    # Annual statements have their own clock. A quarter or an amendment
    # to an older period must never displace the latest fiscal year.
    annuals = sorted(
        (r for r in rows if r["form"].removesuffix("/A") in ("10-K", "20-F", "40-F")
         and _as_date(r["report_date"]) and _as_date(r["filed"])
         and _as_date(r["report_date"]) <= _as_date(r["filed"]) <= today),
        key=lambda r: (r["report_date"], r["filed"], r["accn"]), reverse=True)
    reports = [{"form": r["form"], "filed": r["filed"], "period_end": r["report_date"],
                "accession": r["accn"], "cik": str(cik),
                "url": _filing_url(cik, r["accn"], r["doc"])}
               for r in annuals if r["report_date"] == annuals[0]["report_date"]]
    annual_on_file = sum(1 for r in rows if r["form"] in ("10-K", "10-K/A", "20-F", "20-F/A", "40-F", "40-F/A"))
    regs = sorted([r for r in rows if r["form"] in ("F-1", "F-1/A", "S-1", "S-1/A", "424B4", "424B1", "F-3", "S-3")
                   and _as_date(r["filed"])], key=lambda r: r["filed"])
    foreign = any(r["form"] in ("20-F", "6-K", "F-1", "F-1/A", "40-F") for r in rows)
    listing = {
        "annual_reports_on_file": annual_on_file,
        "registered": ({"form": regs[0]["form"], "filed": regs[0]["filed"]} if regs else None),
        "foreign_filer": foreign,
        "fiscal_year_end": str((submissions or {}).get("fiscalYearEnd") or ""),
    }
    return {
        "issuer_profile": {"cik": str(cik), "sic": str((submissions or {}).get("sic") or ""),
                           "sic_description": (submissions or {}).get("sicDescription"),
                           "source": "SEC submissions"},
        "listing": listing,
        "available": True if saw_items_column else False,
        "reason": "" if saw_items_column else "filing index carried no item codes",
        "signals": signals,
        "lookback_days": lookback_days,
        "filings_scanned": len(window_rows),
        "coverage_start": max(floor, oldest).isoformat(),
        "coverage_end": today.isoformat(),
        "coverage_complete": oldest <= floor,
        "annual_reports": reports,
        # Governance research needs the actual proxy, not a balance-sheet proxy.
        "governance_reports": [{"form": r["form"], "filed": r["filed"],
                                "url": _filing_url(cik, r["accn"], r["doc"])}
                               for r in sorted(rows, key=lambda x: x["filed"], reverse=True)
                               if r["form"] in ("DEF 14A", "DEF 14A/A", "DEFA14A") and r["doc"]
                               and _as_date(r["filed"]) and 0 <= (today - _as_date(r["filed"])).days <= 550][:5],
        "summary_documents": [{"form": r["form"], "filed": r["filed"], "accession": r["accn"],
                               "cik": str(cik), "url": _filing_url(cik, r["accn"], r["doc"])}
                              for r in sorted(rows, key=lambda x: x["filed"], reverse=True)
                              if r["form"] in ("424B4", "6-K") and r["doc"] and _as_date(r["filed"])
                              and 0 <= (today - _as_date(r["filed"])).days <= 500
                              and (r["size"] or 0) >= 1000000][:3],
        "latest_financial_report": ({"form": latest["form"], "period_end": latest["report_date"],
                                     "filed": latest["filed"], "url": _filing_url(cik, latest["accn"], latest["doc"])} if latest else None),
        "recent_filings": [{"form": r["form"], "filed": r["filed"], "period_end": r["report_date"],
                            "url": _filing_url(cik, r["accn"], r["doc"])} for r in recent_filings],
        "worst": signals[0]["severity"] if signals else None,
    }


# ─── Fetch ────────────────────────────────────────────────────────────────────

_SUBMISSIONS_URL = "https://data.sec.gov/submissions/CIK{cik}.json"
_CACHE_TTL = 900
_CACHE: dict[str, tuple[float, dict]] = {}


def clear_cache() -> None:
    _CACHE.clear()


def fetch_filing_signals(ticker: str, *, today: date | None = None, force_refresh: bool = False) -> dict:
    """Signals for a ticker. Never raises — a failure here must not take down
    a page whose main content is fine without it."""
    import copy
    import time as _time

    import fundamentals_engine as fe

    ticker = (ticker or "").upper().strip()
    hit = _CACHE.get(ticker)
    if hit and not force_refresh and (_time.time() - hit[0]) < _CACHE_TTL:
        return copy.deepcopy(hit[1])

    try:
        cik, _name = fe._edgar_cik(ticker)
        if not cik:
            return {"available": False, "reason": "ticker not found at SEC",
                    "signals": []}
        resp = fe._req_module.get(_SUBMISSIONS_URL.format(cik=cik), timeout=12,
                                  headers=fe._EDGAR_HEADERS)
        if resp.status_code != 200:
            return {"available": False,
                    "reason": f"SEC returned {resp.status_code}", "signals": []}
        payload = resp.json()
        if payload.get("cik") is not None and str(payload["cik"]).zfill(10) != str(cik).zfill(10):
            return {"available": False, "reason": "SEC issuer mismatch", "signals": []}
        result = extract_signals(payload, cik=cik, today=today)
    except Exception as exc:
        return {"available": False,
                "reason": f"lookup failed ({type(exc).__name__})", "signals": []}

    if len(_CACHE) > 32:
        _CACHE.pop(min(_CACHE, key=lambda k: _CACHE[k][0]), None)
    _CACHE[ticker] = (_time.time(), copy.deepcopy(result))
    return result
