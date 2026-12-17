"""Fiscal-year evidence remains annual when repeated in quarterly filings."""
from datetime import date, timedelta

import financial_evidence as ev


def balance(metric="goodwill", *, age=330, form="10-Q", value=100):
    today = date.today()
    return ev.fact({"ticker": "EX", "cik": "42", "retrieved_at": today.isoformat()},
                   metric, {"value": value, "unit": "USD", "period_end": (today-timedelta(days=age)).isoformat(),
                            "filed": (today-timedelta(days=30)).isoformat(), "form": form,
                            "tag": metric, "accession": "000000004226000001",
                            "accounting_basis": "US-GAAP"}, "SEC")


def test_annual_balance_comparative_is_not_a_stale_quarter():
    rows = [balance(), balance(form="10-K")]
    assert ev.reconcile(rows, annual_period=True)["status"] == "VERIFIED"
    assert ev.reconcile([rows[0]])["status"] == "STALE"
    assert ev.reconcile([balance(age=500)], annual_period=True)["status"] == "STALE"
    assert ev.reconcile([balance(), balance(value=200)], annual_period=True)["status"] == "CONFLICTING"


def test_shared_report_uses_requested_annual_period_for_balance_metrics():
    rows = [balance("goodwill"), balance("intangible_assets"), balance("assets"), balance("retained_earnings")]
    end = rows[0]["period_end"]
    raw = {"ticker": "EX", "cik": "42", "currency": "USD", "fiscal_period_ends": [end],
           "goodwill": [100], "intangible_assets": [100], "total_assets": [100], "retained_earnings": [100],
           "_observations": rows}
    sections = [{"rows": [{"key": k, "passed": False, "metadata": {"source_endpoint": "annual",
               "period_end": end}} for k in ("goodwill_ratio", "retained_earnings_growth")]}]
    report = ev.report(raw, sections)
    assert not report["blocked_rows"]
    assert all(r["metadata"]["evidence_status"] == "DERIVED" for r in sections[0]["rows"])


def test_actual_quarter_never_uses_annual_freshness():
    row = balance()
    row["period_kind"] = "quarter"
    assert ev.reconcile([row], annual_period=True)["status"] == "STALE"
