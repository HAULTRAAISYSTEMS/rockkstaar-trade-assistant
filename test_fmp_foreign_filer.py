"""SKHY via FMP: the ADS ticker has a profile but no statements; SK hynix's
statements live under 000660.KS. The FMP result must carry dates, currency and
share counts so the report card can use it — and a profile alone must not
block the next source."""
from unittest.mock import patch

import pytest

import fundamentals_engine as fe

INC = [{"date": d, "reportedCurrency": "KRW", "revenue": r, "grossProfit": r * 0.5,
        "operatingIncome": n * 1.1, "netIncome": n, "epsdiluted": n / 690e6,
        "weightedAverageShsOutDil": 690e6}
       for d, r, n in (("2025-12-31", 97e12, 43e12), ("2024-12-31", 66e12, 20e12),
                       ("2023-12-31", 33e12, -9e12), ("2022-12-31", 45e12, 2.4e12))]
BS = [{"date": r["date"], "reportedCurrency": "KRW", "totalAssets": 160e12, "totalLiabilities": 60e12, "totalStockholdersEquity": 100e12,
       "totalDebt": 20e12, "cashAndCashEquivalents": 20e12} for r in INC]
CF = [{"date": r["date"], "reportedCurrency": "KRW", "operatingCashFlow": 60e12, "capitalExpenditure": -25e12, "freeCashFlow": 35e12} for r in INC]


def _fake(endpoint, params=None, ticker=""):
    if endpoint == "profile":
        return [{"companyName": "SK hynix Inc.", "sector": "Technology", "industry": "Semiconductors"}]
    if ticker != "000660.KS":
        return []
    return {"income-statement": INC, "balance-sheet-statement": BS, "cash-flow-statement": CF}.get(endpoint)


def _fmp(fake=_fake, ticker="SKHY"):
    with patch.object(fe, "_FMP_API_KEY", "k"), patch.object(fe, "_fmp_get", side_effect=fake):
        return fe.fetch_fundamentals_fmp(ticker)


def test_statements_come_from_the_home_listing_with_dates_currency_and_shares():
    r = _fmp()
    assert r["statement_symbol"] == "000660.KS"
    assert r["fiscal_period_ends"] == ["2025-12-31", "2024-12-31", "2023-12-31", "2022-12-31"]
    assert r["currency"] == "KRW"
    assert r["diluted_shares"][0] == pytest.approx(690e6)
    assert r["revenue"][0] == pytest.approx(97e12)
    assert r["total_equity"][0] == pytest.approx(100e12)
    assert r["operating_cash_flow"][0] == pytest.approx(60e12)


def test_us_ticker_with_statements_keeps_its_own_symbol():
    def fake(endpoint, params=None, ticker=""):
        if endpoint == "income-statement" and ticker == "ADSK":
            return [dict(INC[0], reportedCurrency="USD")]
        return _fake(endpoint, params, ticker)
    r = _fmp(fake, "ADSK")
    assert "statement_symbol" not in r and r["currency"] == "USD"


def test_profile_alone_is_not_fundamentals():
    only_profile = lambda e, p=None, ticker="": _fake(e, p, "X") if e == "profile" else None
    assert _fmp(only_profile) is None


def test_fmp_years_reach_the_report_card():
    import report_card as rc
    with patch.object(fe, "fetch_fundamentals_edgar", return_value=None), \
         patch.object(fe, "_fetch_fundamentals_fallback", side_effect=lambda t: dict(_fmp(), source="FMP")):
        raw = fe.fetch_fundamentals_raw("SKHY")
    assert "Financial Modeling Prep" in raw["data_source_note"] and "KRW" in raw["data_source_note"]
    d = fe.score_fundamentals(raw)
    d["ticker"] = "SKHY"
    card = rc.build(d)
    assert card["available"], card
    assert card["growth"]["revenue"].get("available")
    assert "KRW" in (card["source_note"] or "")
