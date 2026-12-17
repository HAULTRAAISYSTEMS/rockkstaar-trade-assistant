"""New listings and foreign ADSs: SKHY (000660.KS statements, KRW) and US IPOs
whose EDGAR history is a single partial year."""
from unittest.mock import patch

import pandas as pd
import pytest

import fundamentals_engine as fe
import thesis

COLS = pd.to_datetime(["2025-12-31", "2024-12-31", "2023-12-31", "2022-12-31"])


def _df(rows):
    return pd.DataFrame(rows, index=COLS).T


class _Home:
    info = {"financialCurrency": "KRW"}
    income_stmt = _df({"Total Revenue": [97e12, 66e12, 33e12, 45e12],
                       "Net Income": [43e12, 20e12, -9e12, 2.4e12],
                       "Operating Income": [47e12, 23e12, -8e12, 7e12],
                       "Diluted Average Shares": [690e6, 690e6, 688e6, 688e6]}[k] for k in ())
    balance_sheet = pd.DataFrame()
    cashflow = pd.DataFrame()
    earnings_history = None


def _home():
    h = _Home()
    h.income_stmt = pd.DataFrame({"Total Revenue": [97e12, 66e12, 33e12, 45e12],
                                  "Net Income": [43e12, 20e12, -9e12, 2.4e12],
                                  "Operating Income": [47e12, 23e12, -8e12, 7e12],
                                  "Diluted Average Shares": [690e6, 690e6, 688e6, 688e6]}, index=COLS).T
    h.balance_sheet = pd.DataFrame({"Stockholders Equity": [100e12, 75e12, 55e12, 62e12],
                                    "Total Assets": [160e12, 120e12, 100e12, 104e12],
                                    "Total Debt": [20e12, 22e12, 30e12, 25e12],
                                    "Cash And Cash Equivalents": [20e12, 12e12, 7e12, 5e12]}, index=COLS).T
    h.cashflow = pd.DataFrame({"Operating Cash Flow": [60e12, 30e12, 4e12, 15e12],
                               "Capital Expenditure": [-25e12, -18e12, -8e12, -19e12]}, index=COLS).T
    return h


class _Empty:
    info = {"sector": "Technology", "industry": "Semiconductors", "longName": "SK Hynix Inc"}
    income_stmt = pd.DataFrame()
    financials = pd.DataFrame()
    balance_sheet = pd.DataFrame()
    quarterly_balance_sheet = pd.DataFrame()
    cashflow = pd.DataFrame()
    cash_flow = pd.DataFrame()
    earnings_history = None


class _Probe:
    status_code = 200


def _yf_ticker(symbol, session=None):
    return _home() if symbol == "000660.KS" else _Empty()


def _fallback(ticker="SKHY"):
    import yfinance as yf
    with patch.object(yf, "Ticker", side_effect=_yf_ticker), \
         patch("requests.head", return_value=_Probe()), \
         patch.object(fe, "_FMP_API_KEY", ""):
        return fe._fetch_fundamentals_fallback(ticker)


def test_statements_come_from_the_home_listing_with_dates_and_currency():
    r = _fallback()
    assert r["statement_symbol"] == "000660.KS"
    assert r["fiscal_period_ends"][:2] == ["2025-12-31", "2024-12-31"]
    assert r["currency"] == "KRW"
    assert r["revenue"][0] == pytest.approx(97e12)
    assert r["diluted_shares"][0] == pytest.approx(690e6)


def test_balance_sheet_and_cash_flow_survive_when_the_first_label_exists():
    """`_brow(a) or _brow(b)` raised on a found Series and dropped the block."""
    r = _fallback()
    assert r["total_equity"][0] == pytest.approx(100e12)
    assert r["total_debt"][0] == pytest.approx(20e12)
    assert r["operating_cash_flow"][0] == pytest.approx(60e12)


def test_thin_edgar_gives_way_to_a_longer_fallback():
    thin = {"revenue": [5e9], "ticker": "NEWCO"}
    long = {"revenue": [5e9, 3e9, 2e9], "statement_symbol": "NEWCO", "currency": "USD"}
    with patch.object(fe, "fetch_fundamentals_edgar", return_value=thin), \
         patch.object(fe, "_fetch_fundamentals_fallback", return_value=long):
        out = fe.fetch_fundamentals_raw("NEWCO")
    assert out is long and "Yahoo" in out["data_source_note"]
    with patch.object(fe, "fetch_fundamentals_edgar", return_value=thin), \
         patch.object(fe, "_fetch_fundamentals_fallback", return_value={"revenue": []}):
        assert fe.fetch_fundamentals_raw("NEWCO") is thin


def test_full_edgar_history_is_never_replaced():
    full = {"revenue": [5e9, 4e9, 3e9]}
    with patch.object(fe, "fetch_fundamentals_edgar", return_value=full), \
         patch.object(fe, "_fetch_fundamentals_fallback") as fb:
        assert fe.fetch_fundamentals_raw("AAPL") is full
        fb.assert_not_called()


def test_cycle_peak_is_detected_and_scaled_to_the_typical_margin():
    hist = [{"revenue": 97, "net_income": 43}, {"revenue": 66, "net_income": 20},
            {"revenue": 33, "net_income": -9}, {"revenue": 45, "net_income": 2.4}]
    p = thesis.cycle_peak(hist)
    assert p and p["latest"] == pytest.approx(43 / 97) and p["factor"] < 0.6
    steady = [{"revenue": 100, "net_income": 30}] * 4
    assert thesis.cycle_peak(steady) is None


def test_foreign_currency_does_not_print_a_dollar_market_cap():
    c = thesis.model_cautions([], 129.0, 7.3e12, currency="KRW")
    texts = " ".join(x["text"] for x in c)
    assert "$942" not in texts and "KRW" in texts
    usd = thesis.model_cautions([], 200.0, 5e9, currency="USD")
    assert any(x["key"] == "mega_cap" for x in usd)


def test_skhy_shaped_card_withholds_unverified_grade_and_labels_currency():
    import report_card as rc
    d = fe.score_fundamentals(_fallback())
    d["ticker"] = "SKHY"
    c = rc.build(d)
    chk = {x["key"]: x for x in c["checks"]}
    assert not c["grade"]["available"]
    rubric = c["industry_rubric"]
    assert rubric["kind"] == "semis" and not rubric["eligible"]
    assert chk["midcycle_profit"]["metadata"]["raw_value"] == 2
    assert chk["midcycle_profit"]["metadata"]["evidence_status"] == "ESTIMATED"
    assert chk["cash_margin"]["metadata"]["raw_value"] == pytest.approx(60 / 97)
    assert "midcycle_profit" in rubric["unverified_required"]
    assert "KRW" in (c["source_note"] or "")
