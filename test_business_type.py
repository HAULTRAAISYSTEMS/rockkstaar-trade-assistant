"""Grading by type of business: banks, insurers, payments, lending-arm industrials."""
from unittest.mock import patch

import business_type as bt
import fundamentals_engine as fe
import mcff_drafts
from test_edgar_pipeline import _Resp, facts


def _raw(ticker="KLAC", **extra):
    with patch.object(fe, "_edgar_cik", return_value=("0000319201", "Sample Co")), \
         patch.object(fe._req_module, "get", return_value=_Resp(facts())):
        raw = fe.fetch_fundamentals_edgar("KLAC")
    raw["ticker"] = ticker
    raw.update(extra)
    return raw


def _rows(card):
    return {r["key"]: r for s in card["sections"] for r in s["rows"]}


def test_classify_from_filing_text_and_tickers():
    assert bt.classify("XYZBANK", hints={"deposits": 400e9, "total_assets": 1000e9}) == "bank"
    assert bt.classify("ZZZ", hints={"premiums": 5e9}) == "insurer"
    assert bt.classify("ZZZ", "Financial Services", "Banks—Regional") == "bank"
    assert bt.classify("ZZZ", "Financial Services", "Insurance—Property & Casualty") == "insurer"
    assert bt.classify("V") == bt.classify("MA") == "payments"
    assert bt.classify("DE") == bt.classify("CAT") == "captive"
    assert bt.classify("KLAC", "Technology", "Semiconductor Equipment") == "standard"
    assert bt.classify("AAPL", hints={"deposits": 1e9, "total_assets": 350e9}) == "standard"   # deposits too small


def test_standard_company_is_graded_as_before():
    card = fe.score_fundamentals(_raw())
    assert card["business_type"] == "standard" and card["business_note"] is None
    assert not any(r.get("not_used") for r in _rows(card).values())


def test_bank_skips_industrial_checks_and_adds_bank_checks():
    raw = _raw("JPM")
    std = fe.score_fundamentals(_raw())
    card = fe.score_fundamentals(raw)
    rows = _rows(card)
    assert card["business_type"] == "bank" and "deposits" in card["business_note"]
    for k in ("current_ratio", "debt_to_equity", "gross_margin", "roic", "fcf_positive"):
        assert rows[k]["not_used"] and rows[k]["avail"] == 0 and rows[k]["value"] == "Not used"
    assert "roa" in rows and "book_value_growth" in rows
    assert rows["roe"]["label"] == "ROE > 12%"
    assert card["total_metrics"] < std["total_metrics"] + 2
    assert not any(f["key"] == "current_ratio_below_1" for f in card["red_flags"])


def test_payments_keeps_goodwill_row_but_not_as_a_red_flag():
    raw = _raw("V")
    raw["goodwill"] = [x * 50 if x else x for x in (raw.get("goodwill") or [1e9])]
    card = fe.score_fundamentals(raw)
    rows = _rows(card)
    assert card["business_type"] == "payments" and rows["current_ratio"]["not_used"]
    assert "goodwill_ratio" in rows and not rows["goodwill_ratio"].get("not_used")
    assert not any(f["key"] in ("goodwill_over_30pct", "current_ratio_below_1") for f in card["red_flags"])


def test_captive_skips_debt_checks_and_drafts_use_roe():
    card = fe.score_fundamentals(_raw("DE", roe=28.0))
    rows = _rows(card)
    assert card["business_type"] == "captive"
    assert rows["debt_to_equity"]["not_used"] and rows["roic"]["not_used"] and not rows["gross_margin"].get("not_used")
    d = mcff_drafts.drafts(card)
    texts = " ".join(s["text"] for s in d["moat"]["signals"])
    assert "Return on equity 28.0%" in texts and "Return on invested capital" not in texts
    assert not any("Debt-to-equity" in s["text"] for s in d["ceo"]["signals"])


def test_bank_drafts_skip_gross_margin_and_use_roe():
    card = fe.score_fundamentals(_raw("JPM", roe=16.0))
    d = mcff_drafts.drafts(card)
    texts = " ".join(s["text"] for s in d["moat"]["signals"])
    assert "Gross margin" not in texts and "Return on equity 16.0% — the measure used for banks" in texts


def test_a_small_captive_insurance_unit_does_not_make_an_insurer():
    # Quanta Services-style contractor: some premiums booked, revenue far larger.
    assert bt.classify("PWR", hints={"premiums": 40e6, "revenue": 7.6e9}) == "standard"
    assert bt.classify("ZZZ", hints={"premiums": 5e9, "revenue": 6e9}) == "insurer"
