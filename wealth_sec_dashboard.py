"""SEC fact presentation: source-first, never invent missing values."""
from wealth_sec_periods import BALANCE_METRICS, select_rows, previous_row


def build_dashboard(evidence, *, today=None):
    facts = evidence.get("facts") or {}
    metrics = {}
    for key, entries in facts.items():
        rows = select_rows(key, entries, today)
        latest = rows[0] if rows else None
        previous = previous_row(key, rows)
        change = None
        if latest and previous and previous["value"] and latest["tag"] == previous["tag"]:
            # Period-length metadata absent: never compare flows as QoQ/YoY.
            if key in BALANCE_METRICS:
                change = round((latest["value"] / previous["value"] - 1) * 100, 2)
        metrics[key] = {"status": "reported" if latest else "missing", "latest": latest,
                        "previous": previous, "balance_sheet_change_pct": change,
                        "warning": "Cash-flow and income period durations require verification" if key not in BALANCE_METRICS else None}
    return {"ticker": evidence.get("ticker"), "cik": evidence.get("cik"),
            "status": evidence.get("status"), "metrics": metrics,
            "filings": evidence.get("filings") or [], "warnings": evidence.get("warnings") or [],
            "source": "SEC EDGAR XBRL; values as filed, not adjusted",
            "valuation_ready": False}
