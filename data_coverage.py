"""Nightly data-coverage check: find every stock whose filings the app reads
incompletely, before the owner finds it on a page.

For each tracked stock (watchlists, saved valuations, saved quarters) it
downloads the company's SEC facts once — free, no FMP or Finnhub calls — and
asks the same two readers the pages use:

  * Seven checks (quarter_facts.latest_quarter): which of the quarter's
    figures came back empty, and what kind of company it was read as;
  * the valuation's quarter history (intel_hub.build_quarters): revenue,
    operating cash flow, capital spending, operating income, debt, cash,
    stock pay, diluted shares, EPS.

Every gap is listed with the concepts the company DID file recently that look
like the missing line (for PWR's debt that would have been
LongTermDebtAndCapitalLeaseObligations), so a mapping fix takes minutes.

The run is slow on purpose: one company at a time, a pause between them, and
the SEC download slot shared with the pages, so it never competes with a
person using the app. It runs from 1:00 to 5:00 AM Eastern, oldest check
first, and re-checks a company at most once a day.
"""
from __future__ import annotations

import json
import logging
import re
import threading
import time
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

logger = logging.getLogger(__name__)

ET = ZoneInfo("America/New_York")
WINDOW = (1, 5)                 # ET hours the nightly run may work in
PER_NIGHT = 150
PAUSE_S = 20                    # between companies
RECHECK_H = 20
STALE_DAYS = 200                # newest quarter older than this: the filer may have stopped tagging it

# Seven-checks figures that a bank / insurer / unclassified balance sheet
# legitimately doesn't have.
NOT_EXPECTED = {
    "bank": {"cogs", "cogsP", "ca", "caP", "cl", "clP", "ar", "arP", "opex", "opexP"},
    "insurer": {"cogs", "cogsP", "ca", "caP", "cl", "clP", "ar", "arP"},
    "reit": {"cogs", "cogsP", "ca", "caP", "cl", "clP"},
    "unclassified": {"ca", "caP", "cl", "clP"},
}
SEVEN_LABELS = {
    "rev": "Revenue", "cogs": "Cost of revenue", "opex": "Operating expenses", "opinc": "Operating income",
    "ni": "Net income", "sh": "Diluted shares", "eps": "Diluted EPS", "ca": "Current assets",
    "cl": "Current liabilities", "ar": "Accounts receivable", "niy": "Net income (year to date)",
    "cfo": "Operating cash flow (year to date)", "capex": "Capital spending (year to date)",
    "revYtd": "Revenue (year to date)",
}
VALUATION_KEYS = {
    "revenue": ("Revenue", r"Revenue"),
    "cfo": ("Operating cash flow", r"NetCashProvidedBy.*Operating"),
    "capex": ("Capital spending", r"PaymentsToAcquire|CapitalExpenditure"),
    "operating_income": ("Operating income", r"OperatingIncome|IncomeLossFromContinuingOperationsBefore"),
    "debt": ("Total debt", r"Debt|Borrowing|NotesPayable|SeniorNotes"),
    "cash": ("Cash", r"^Cash"),
    "sbc": ("Stock-based pay", r"ShareBased|StockBased|StockCompensation"),
    "diluted_shares": ("Diluted shares", r"WeightedAverage.*Diluted|DilutedShares"),
    "eps": ("Diluted EPS", r"EarningsPerShare"),
}


# ── storage ─────────────────────────────────────────────────────────────────

def _create(conn) -> None:
    conn.execute("""
        CREATE TABLE IF NOT EXISTS data_coverage (
            ticker TEXT PRIMARY KEY,
            checked_at REAL NOT NULL,
            status TEXT NOT NULL,
            company TEXT,
            shape TEXT,
            period_end TEXT,
            gaps TEXT,
            error TEXT
        )
    """)


def ensure_tables(conn) -> None:
    from database import ensure_schema
    ensure_schema(conn, "data_coverage", ["data_coverage"], _create)


def _db(conn=None):
    if conn is not None:
        return conn, False
    from database import get_db
    return get_db(), True


def tracked(conn) -> list[str]:
    """Every stock the owner follows or has researched."""
    out: set[str] = set()
    queries = [
        "SELECT DISTINCT UPPER(ticker) FROM watchlist_stocks",
        "SELECT DISTINCT UPPER(ticker) FROM intel_snapshots WHERE kind = 'intrinsic'",
        "SELECT DISTINCT UPPER(ticker) FROM quarter_entries",
    ]
    for q in queries:
        try:
            out |= {r[0] for r in conn.execute(q).fetchall() if r[0]}
        except Exception as exc:          # a table that doesn't exist yet
            logger.debug("coverage universe: %s", exc)
            try:
                conn.rollback()
            except Exception:
                pass
    return sorted(t for t in out if re.fullmatch(r"[A-Z][A-Z0-9.\-]{0,9}", t))


# ── one company ─────────────────────────────────────────────────────────────

def _recent_tags(facts: dict, since: str) -> dict[str, str]:
    """us-gaap concepts with a fact ending on or after `since` → newest end."""
    out = {}
    for tag, node in (((facts or {}).get("facts") or {}).get("us-gaap") or {}).items():
        best = ""
        for rows in ((node or {}).get("units") or {}).values():
            for f in rows if isinstance(rows, list) else []:
                e = str(f.get("end") or "")
                if e >= since and e > best:
                    best = e
        if best:
            out[tag] = best
    return out


def candidates(recent: dict[str, str], pattern: str, used: set[str], n: int = 6) -> list[str]:
    rx = re.compile(pattern)
    hits = [t for t in recent if rx.search(t) and t not in used]
    hits.sort(key=lambda t: (-int(recent[t].replace("-", "") or 0), len(t)))
    return hits[:n]


def audit(ticker: str, facts: dict | None, cik: str | None, *, today: date | None = None) -> dict:
    """Gaps for one company from its SEC facts (pure: no network)."""
    import intel_hub
    import quarter_facts
    today = today or date.today()
    t = ticker.upper()
    if not facts:
        return {"ticker": t, "status": "error", "error": "No SEC company facts (foreign filer, new listing, or SEC unavailable)",
                "gaps": [], "shape": None, "period_end": None, "company": None}
    gaps = []
    filed = quarter_facts.latest_quarter(t, facts=facts)
    shape = (filed or {}).get("profile", {}).get("shape") if filed else quarter_facts.detect_shape(facts)
    period_end = (filed or {}).get("period_end")
    since = ((datetime.fromisoformat(period_end) - timedelta(days=400)).date().isoformat()
             if period_end else (today - timedelta(days=500)).isoformat())
    recent = _recent_tags(facts, since)
    if not filed:
        gaps.append({"area": "Seven checks", "figure": "Latest quarter", "why": "no quarterly revenue found",
                     "candidates": candidates(recent, r"Revenue", set())})
    else:
        if period_end and (today - date.fromisoformat(period_end)).days > STALE_DAYS:
            gaps.append({"area": "Seven checks", "figure": "Latest quarter",
                         "why": f"newest quarter read is {period_end}: the company may have switched revenue concepts",
                         "candidates": candidates(recent, r"Revenue", set())})
        skip = NOT_EXPECTED.get(shape, set())
        fields = filed.get("fields") or {}
        used = {f.get("tag") for f in fields.values() if isinstance(f, dict)}
        for key, label in SEVEN_LABELS.items():
            if key in skip or key in fields:
                continue
            pat = {"rev": r"Revenue", "cogs": r"Cost", "opex": r"Expense", "opinc": r"OperatingIncome",
                   "ni": r"NetIncome|ProfitLoss", "sh": r"WeightedAverage.*Diluted", "eps": r"EarningsPerShare",
                   "ca": r"AssetsCurrent", "cl": r"LiabilitiesCurrent", "ar": r"Receivable",
                   "niy": r"NetIncome|ProfitLoss", "cfo": r"NetCashProvidedBy.*Operating",
                   "capex": r"PaymentsToAcquire", "revYtd": r"Revenue"}[key]
            gaps.append({"area": "Seven checks", "figure": label, "why": "empty for the latest quarter",
                         "candidates": candidates(recent, pat, used)})
    try:
        qs = intel_hub.build_quarters(facts, cik)
    except Exception as exc:
        qs = []
        gaps.append({"area": "Valuation", "figure": "Quarter history", "why": f"could not be built ({type(exc).__name__})",
                     "candidates": []})
    if qs:
        q = qs[-1]
        used = {f.get("tag") for f in (q.get("fact_sources") or {}).values() if isinstance(f, dict)}
        for key, (label, pat) in VALUATION_KEYS.items():
            if key == "operating_income" and (q.get("operating_income") is not None or q.get("pretax") is not None):
                continue
            if key == "debt" and q.get("debt") is not None:
                continue
            if key == "debt" and shape in ("bank", "insurer"):
                continue
            if q.get(key) is None:
                gaps.append({"area": "Valuation", "figure": label, "why": f"empty for {q.get('period_end')}",
                             "candidates": candidates(recent, pat, used)})
        if q.get("cash_tag") == intel_hub.COMBINED_CASH and not q.get("cash_disclosure"):
            gaps.append({"area": "Valuation", "figure": "Cash",
                         "why": "XBRL combines cash and restricted funds. The valuation needs a same-date filing breakdown.",
                         "candidates": candidates(recent, r"^Cash", used)})
    elif filed:
        gaps.append({"area": "Valuation", "figure": "Quarter history", "why": "no quarters could be built",
                     "candidates": []})
    return {"ticker": t, "status": "gaps" if gaps else "ok", "company": facts.get("entityName"),
            "shape": shape, "period_end": period_end, "gaps": gaps, "error": None}


def save(result: dict, conn=None, *, now: float | None = None) -> None:
    conn, owns = _db(conn)
    try:
        ensure_tables(conn)
        vals = (now or time.time(), result["status"], result.get("company"), result.get("shape"),
                result.get("period_end"), json.dumps(result.get("gaps") or []), result.get("error"))
        if conn.execute("SELECT 1 FROM data_coverage WHERE ticker=?", (result["ticker"],)).fetchone():
            conn.execute("UPDATE data_coverage SET checked_at=?, status=?, company=?, shape=?, period_end=?, gaps=?, "
                         "error=? WHERE ticker=?", vals + (result["ticker"],))
        else:
            conn.execute("INSERT INTO data_coverage (ticker, checked_at, status, company, shape, period_end, gaps, error) "
                         "VALUES (?,?,?,?,?,?,?,?)", (result["ticker"],) + vals)
        conn.commit()
    finally:
        if owns:
            conn.close()


def check(ticker: str, conn=None, *, fetch=None) -> dict:
    """Download one company's SEC facts and audit it. Never raises."""
    import quarter_facts
    fetch = fetch or quarter_facts.fetch_facts
    try:
        facts, cik = fetch(ticker)
        result = audit(ticker, facts, cik)
    except Exception as exc:
        logger.info("coverage %s: %s", ticker, exc)
        result = {"ticker": ticker.upper(), "status": "error", "error": f"{type(exc).__name__}: {exc}"[:200],
                  "gaps": [], "shape": None, "period_end": None, "company": None}
    save(result, conn)
    return result


def report(conn=None) -> dict:
    conn, owns = _db(conn)
    try:
        ensure_tables(conn)
        rows = conn.execute("SELECT ticker, checked_at, status, company, shape, period_end, gaps, error "
                            "FROM data_coverage ORDER BY CASE status WHEN 'gaps' THEN 0 WHEN 'error' THEN 1 ELSE 2 END, ticker").fetchall()
        items = []
        for r in rows:
            try:
                gaps = json.loads(r[6] or "[]")
            except ValueError:
                gaps = []
            items.append({"ticker": r[0], "checked_at": r[1], "status": r[2], "company": r[3], "shape": r[4],
                          "period_end": r[5], "gaps": gaps, "error": r[7]})
        universe = tracked(conn)
        done = {i["ticker"] for i in items}
        return {"items": items, "tracked": len(universe), "checked": len(done & set(universe)),
                "with_gaps": sum(1 for i in items if i["status"] == "gaps"),
                "errors": sum(1 for i in items if i["status"] == "error"),
                "ok": sum(1 for i in items if i["status"] == "ok"),
                "pending": sorted(set(universe) - done)}
    finally:
        if owns:
            conn.close()


def due(conn, now: float | None = None, limit: int = PER_NIGHT) -> list[str]:
    """Tracked stocks not checked in RECHECK_H hours, oldest check first."""
    now = now or time.time()
    ensure_tables(conn)
    last = {r[0]: r[1] for r in conn.execute("SELECT ticker, checked_at FROM data_coverage").fetchall()}
    todo = [t for t in tracked(conn) if now - (last.get(t) or 0) >= RECHECK_H * 3600]
    todo.sort(key=lambda t: last.get(t) or 0)
    return todo[:limit]


def in_window(now: datetime | None = None) -> bool:
    h = (now or datetime.now(ET)).astimezone(ET).hour
    return WINDOW[0] <= h < WINDOW[1]


def run_night(*, conn=None, fetch=None, sleep=time.sleep, now=None, window=in_window) -> int:
    """Check due stocks while inside the night window. Returns how many ran."""
    conn, owns = _db(conn)
    n = 0
    try:
        for t in due(conn, now):
            if not window():
                break
            check(t, conn, fetch=fetch)
            n += 1
            sleep(PAUSE_S)
        return n
    finally:
        if owns:
            conn.close()


def loop() -> None:
    """Leader-only background loop: wakes every 10 minutes, works only at night."""
    while True:
        try:
            from background_leader import is_leader
            if is_leader() and in_window():
                n = run_night()
                if n:
                    logger.info("data coverage: checked %d companies", n)
        except Exception as exc:
            logger.warning("data coverage loop: %s", type(exc).__name__)
        time.sleep(600)


_thread: threading.Thread | None = None


def start_background() -> None:
    global _thread
    if _thread and _thread.is_alive():
        return
    _thread = threading.Thread(target=loop, daemon=True, name="data-coverage")
    _thread.start()


# ── per-company data map ───────────────────────────────────────────────────

# Figures the valuation reads from the latest quarter, and where each one came from.
MAP_FIELDS = [
    ("revenue", "Revenue"), ("operating_income", "Operating income"), ("net_income", "Net income"),
    ("cfo", "Operating cash flow"), ("capex", "Capital spending"), ("sbc", "Stock-based pay"),
    ("diluted_shares", "Diluted shares"), ("eps", "Diluted EPS"), ("equity", "Shareholders' equity"),
    ("cash", "Cash"), ("debt", "Total debt"),
]
# Figures the valuation gets from market-data providers, not SEC filings.
PROVIDER_FIELDS = [
    ("price", "Share price", "Yahoo / Schwab quote"),
    ("float", "Float and shares outstanding", "Yahoo, with SEC cover-page shares as the fallback"),
    ("news", "News and catalysts", "Benzinga via Alpaca, Finnhub"),
    ("analysts", "Estimates and grades", "FMP"),
]


def data_map(ticker: str, facts: dict | None = None, cik: str | None = None) -> dict:
    """For one company: every figure the valuation reads, its value, the SEC
    concept it came from, and what is missing. Provider figures are listed
    but not checked here (their live health is on the admin data-health page)."""
    import intel_hub
    t = ticker.upper()
    if facts is None:
        import fundamentals_engine as fe
        cik, _name = fe._edgar_cik(t)
        facts = intel_hub.fetch_concepts(cik) if cik else {}
    if not facts:
        return {"ticker": t, "status": "error", "error": "No SEC company facts for this ticker",
                "sec": [], "providers": []}
    qs = intel_hub.build_quarters(facts, cik)
    if not qs:
        return {"ticker": t, "status": "error", "error": "No quarters could be built from the SEC facts",
                "sec": [], "providers": []}
    q = qs[-1]
    sources = q.get("fact_sources") or {}
    rows = []
    for key, label in MAP_FIELDS:
        value = q.get(key)
        if key == "cash" and q.get("cash_tag") == intel_hub.COMBINED_CASH:
            label = "Cash including restricted funds"
        src = sources.get(key) or {}
        if value is None and key == "diluted_shares":
            value = (src or {}).get("value")
        if value is None:
            rows.append({"field": label, "value": None, "source": None, "status": "missing",
                         "note": "no matching concept was filed for this quarter"})
            continue
        derived = key in set(q.get("derived") or [])
        source = (src or {}).get("tag") or (q.get("debt_basis") if key == "debt" else None)
        rows.append({"field": label, "value": value, "source": source,
                     "period_end": q.get("period_end"), "status": "derived" if derived else "ok"})
    providers = [{"field": label, "source": source, "status": "not checked here"}
                 for _key, label, source in PROVIDER_FIELDS]
    gaps = sum(1 for r in rows if r["status"] == "missing")
    return {"ticker": t, "status": "gaps" if gaps else "ok", "company": facts.get("entityName"),
            "period_end": q.get("period_end"), "sec": rows, "providers": providers, "error": None}
