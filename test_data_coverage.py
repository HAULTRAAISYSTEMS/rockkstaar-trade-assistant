"""Nightly data-coverage check. Company facts below are made-up fixtures in
EDGAR's shape."""
from datetime import date, datetime, timezone

import pytest

import database
import data_coverage as dc


def fact(start, end, val, form="10-Q", filed=None):
    f = {"end": end, "val": val, "form": form, "filed": filed or end, "accn": "0000000000-26-000001"}
    if start:
        f["start"] = start
    return f


def company(debt_tag="LongTermDebtAndCapitalLeaseObligations", *, insurer_tag=False):
    q = [("2026-04-01", "2026-06-30"), ("2026-07-01", "2026-09-30")]
    usd = lambda rows: {"units": {"USD": rows}}
    us = {
        "RevenueFromContractWithCustomerExcludingAssessedTax": usd([fact(a, b, 7000e6) for a, b in q]),
        "CostOfRevenue": usd([fact(a, b, 6000e6) for a, b in q]),
        "OperatingIncomeLoss": usd([fact(a, b, 500e6) for a, b in q]),
        "NetIncomeLoss": usd([fact(a, b, 300e6) for a, b in q]),
        "EarningsPerShareDiluted": {"units": {"USD/shares": [fact(a, b, 2.0) for a, b in q]}},
        "WeightedAverageNumberOfDilutedSharesOutstanding": {"units": {"shares": [fact(a, b, 150e6) for a, b in q]}},
        "NetCashProvidedByUsedInOperatingActivities": usd([fact("2026-01-01", "2026-06-30", 900e6),
                                                          fact("2026-01-01", "2026-09-30", 1500e6)]),
        "PaymentsToAcquirePropertyPlantAndEquipment": usd([fact("2026-01-01", "2026-06-30", 200e6),
                                                          fact("2026-01-01", "2026-09-30", 320e6)]),
        "ShareBasedCompensation": usd([fact("2026-01-01", "2026-06-30", 60e6), fact("2026-01-01", "2026-09-30", 95e6)]),
        "AssetsCurrent": usd([fact(None, "2026-09-30", 15707e6), fact(None, "2025-12-31", 14000e6)]),
        "LiabilitiesCurrent": usd([fact(None, "2026-09-30", 13494e6), fact(None, "2025-12-31", 12000e6)]),
        "AccountsReceivableNetCurrent": usd([fact(None, "2026-09-30", 10144e6), fact(None, "2025-12-31", 9000e6)]),
        "CashAndCashEquivalentsAtCarryingValue": usd([fact(None, "2026-09-30", 2315e6)]),
        debt_tag: usd([fact(None, "2026-09-30", 6351.7e6)]),
        "DebtCurrent": usd([fact(None, "2026-09-30", 639.3e6)]),
    }
    if insurer_tag:
        us["LiabilityForClaimsAndClaimsAdjustmentExpense"] = usd([fact(None, "2026-09-30", 1349e6)])
    return {"entityName": "Contractor Co", "facts": {"us-gaap": us}}


def _seed(conn):
    cols = {r[1] for r in conn.execute("PRAGMA table_info(users)").fetchall()}
    extra = ", created_at" if "created_at" in cols else ""
    if not conn.execute("SELECT 1 FROM users WHERE id = 1").fetchone():
        conn.execute(f"INSERT INTO users (id, username, password_hash{extra}) VALUES (1, 'u', 'x'{', datetime()' if extra else ''})")
    wcols = {r[1] for r in conn.execute("PRAGMA table_info(watchlists)").fetchall()}
    wextra = ", created_at" if "created_at" in wcols else ""
    conn.execute(f"INSERT INTO watchlists (id, user_id, name{wextra}) VALUES (99, 1, 'w'{', datetime()' if wextra else ''})")
    conn.execute("DELETE FROM watchlist_stocks")          # only the fixture's tickers


@pytest.fixture
def conn(tmp_path, monkeypatch):
    monkeypatch.setattr(database, "DB_PATH", str(tmp_path / "c.db"))
    database.init_db()
    c = database.get_db()
    yield c
    c.close()


def test_a_company_the_app_reads_fully_has_no_gaps():
    r = dc.audit("PWRX", company(insurer_tag=True), "1050915", today=date(2026, 12, 13))
    assert r["shape"] == "operating"              # self-insurance reserves don't make an insurer
    assert r["status"] == "ok", r["gaps"]


def test_an_unmapped_debt_concept_is_listed_with_the_filed_candidates():
    r = dc.audit("ZZZQ", company(debt_tag="SeniorNotesNoncurrent"), "1", today=date(2026, 12, 13))
    debt = next(g for g in r["gaps"] if g["figure"] == "Total debt")
    assert r["status"] == "gaps" and debt["area"] == "Valuation"
    assert "SeniorNotesNoncurrent" in debt["candidates"]


def test_stale_quarter_and_missing_facts():
    r = dc.audit("OLDQ", company(), "1", today=date(2027, 9, 1))
    assert any(g["figure"] == "Latest quarter" and "2026-09-30" in g["why"] for g in r["gaps"])
    e = dc.audit("FORQ", None, None)
    assert e["status"] == "error" and "No SEC company facts" in e["error"]


def test_check_saves_and_report_lists_tracked_and_pending(conn):
    _seed(conn)
    for t in ("PWRX", "ZZZQ", "NEWQ"):
        conn.execute("INSERT INTO watchlist_stocks (watchlist_id, ticker, added_date) VALUES (99, ?, datetime())", (t,))
    conn.commit()
    assert dc.tracked(conn) == ["NEWQ", "PWRX", "ZZZQ"]
    dc.check("PWRX", conn, fetch=lambda t: (company(), "1"))
    dc.check("ZZZQ", conn, fetch=lambda t: (company(debt_tag="SeniorNotesNoncurrent"), "1"))
    rep = dc.report(conn)
    assert rep["tracked"] == 3 and rep["checked"] == 2 and rep["with_gaps"] == 1 and rep["pending"] == ["NEWQ"]
    assert rep["items"][0]["ticker"] == "ZZZQ"               # gaps listed first
    # Re-checked at most once per RECHECK_H hours, oldest first.
    assert dc.due(conn) == ["NEWQ"]


def test_night_run_respects_the_window_and_pauses(conn):
    _seed(conn)
    conn.execute("INSERT INTO watchlist_stocks (watchlist_id, ticker, added_date) VALUES (99, 'AAAQ', datetime())")
    conn.execute("INSERT INTO watchlist_stocks (watchlist_id, ticker, added_date) VALUES (99, 'BBBQ', datetime())")
    conn.commit()
    slept = []
    assert dc.run_night(conn=conn, fetch=lambda t: (company(), "1"), sleep=slept.append, window=lambda: False) == 0
    assert dc.run_night(conn=conn, fetch=lambda t: (company(), "1"), sleep=slept.append, window=lambda: True) == 2
    assert slept == [dc.PAUSE_S, dc.PAUSE_S]
    assert dc.in_window(datetime(2026, 12, 14, 7, 30, tzinfo=timezone.utc))        # 2:30 AM ET
    assert not dc.in_window(datetime(2026, 12, 14, 15, 0, tzinfo=timezone.utc))    # 10 AM ET


def test_admin_page_and_check_now(conn, monkeypatch):
    import web_app
    import quarter_facts
    monkeypatch.setattr(quarter_facts, "fetch_facts", lambda t: (company(debt_tag="SeniorNotesNoncurrent"), "1"))
    monkeypatch.setitem(web_app.app.config, "WTF_CSRF_ENABLED", False)
    c = web_app.app.test_client()
    assert c.get("/api/admin/data-coverage").status_code in (401, 403)     # signed out
    with c.session_transaction() as s:
        s["user_id"] = 1
        s["is_admin"] = True
    r = c.post("/admin/data-coverage/check", json={"ticker": "zzzq"}).get_json()
    assert r["ok"] and r["result"]["status"] == "gaps"
    html = c.get("/admin/data-coverage").get_data(as_text=True)
    assert "ZZZQ" in html and "SeniorNotesNoncurrent" in html and "Data coverage" in html
    assert c.post("/admin/data-coverage/check", json={"ticker": "bad ticker!"}).status_code == 400


def test_data_map_lists_each_figure_with_its_source_and_marks_missing_ones():
    import intel_hub as hub
    import data_coverage as dc
    from test_intel_hub import facts
    f = facts()
    us = f["facts"]["us-gaap"]
    us.pop("NetIncomeLoss", None)
    m = dc.data_map("TEST", facts=f, cik="1234")
    rows = {r["field"]: r for r in m["sec"]}
    assert rows["Revenue"]["status"] == "ok" and rows["Revenue"]["value"] is not None
    assert rows["Revenue"]["source"] == "RevenueFromContractWithCustomerExcludingAssessedTax"
    assert rows["Net income"]["status"] == "missing"
    assert rows["Total debt"]["source"] == "LongTermDebt"
    assert {p["field"] for p in m["providers"]} >= {"Share price", "News and catalysts"}
    assert m["status"] == "gaps"


def test_data_map_reports_error_without_facts():
    import data_coverage as dc
    assert dc.data_map("NONE", facts={}, cik=None)["status"] == "error"
