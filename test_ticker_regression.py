"""Ticker regression suite for the Thesis & Valuation page (Dec 2026).

NVDA, KLAC, GOOG, PLTR, TSLA use the dated SEC filing fixture
(tests/fixtures/sec_valuation_2026_q4.json). Statement totals and diluted
shares for those are already pinned in test_valuation_filing_regression.py.
This file checks the things that sit on top: identity, share classes, splits,
model routing, the confidence gate and the six zone boundaries.

MS, AXP, DE, ADSK and HACK have no filing fixture in the repo. For those the
tests check only routing (which models apply). The inputs are labelled stubs,
not real financials, and they assert no dollar figures.
"""
import copy

import pytest

import fundamentals_engine as fe
import intel_hub
import intrinsic_research as research
import intrinsic_value as iv
import valuation_router as vr
from test_valuation_filing_regression import FIXTURES, REFERENCE, TODAY, filed_data

FILED = ("NVDA", "KLAC", "GOOG", "PLTR", "TSLA")
# Industry labels as the fundamentals feed names them (routing input only).
INDUSTRY = {
    "NVDA": ("Technology", "Semiconductors"),
    "KLAC": ("Technology", "Semiconductor Equipment & Materials"),
    "GOOG": ("Communication Services", "Internet Content & Information"),
    "PLTR": ("Technology", "Software - Infrastructure"),
    "TSLA": ("Consumer Cyclical", "Auto Manufacturers"),
}
ENTITY = {"NVDA": "NVIDIA", "KLAC": "KLA", "GOOG": "Alphabet", "PLTR": "Palantir", "TSLA": "Tesla"}


def fund_from(ticker, data):
    """A fundamentals-shaped dict built from the filed inputs, for the router."""
    sector, industry = INDUSTRY[ticker]
    return {"sector": sector, "industry": industry,
            "business_history": [{"period_end": data["period_end"], "revenue": data["revenue"],
                                  "net_income": data["earnings"], "cfo": data["cfo"], "capex": data["capex"]}],
            "capital": {"debt": data["debt"], "equity": data["equity"]}}


# ── Identity ────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("ticker", FILED)
def test_fixture_is_the_right_issuer_and_filing(ticker):
    fx = FIXTURES[ticker]
    assert ENTITY[ticker].lower() in fx["entity"].lower()
    assert str(fx["cik"]) in fx["filing"]                     # the filing URL belongs to that CIK
    assert fx["bars"]["symbol"] == ticker and fx["bars"]["currency"] == "USD"
    _, data = filed_data(ticker)
    assert data["filing_url"] == fx["filing"] and data["period_end"] == fx["period"]


def test_ticker_lookup_is_exact_and_case_insensitive(monkeypatch):
    stub = {str(i): {"cik_str": FIXTURES[t]["cik"], "ticker": t, "title": FIXTURES[t]["entity"]}
            for i, t in enumerate(FILED)}
    stub["99"] = {"cik_str": FIXTURES["GOOG"]["cik"], "ticker": "GOOGL", "title": FIXTURES["GOOG"]["entity"]}
    monkeypatch.setattr(fe, "_edgar_tickers_cache", stub)
    monkeypatch.setattr(fe, "_CIK_OVERRIDES", {})
    for t in FILED:
        assert fe._edgar_cik(t.lower()) == (str(FIXTURES[t]["cik"]).zfill(10), FIXTURES[t]["entity"])
    assert fe._edgar_cik("GOOGL")[0] == fe._edgar_cik("GOOG")[0]   # one issuer, two listed classes
    assert fe._edgar_cik("KLA") == (None, None)                    # no prefix matching
    assert fe._edgar_cik("HACK") == (None, None)                   # an ETF has no corporate filer here


# ── Share classes and splits ────────────────────────────────────────────────

def test_goog_and_googl_get_the_same_all_class_share_count_and_value():
    _, goog = filed_data("GOOG")
    fx = copy.deepcopy(FIXTURES["GOOG"])
    fx["bars"]["symbol"] = "GOOGL"
    rows = intel_hub.build_quarters(fx, fx["cik"])
    rows[-1]["cover_shares"] = intel_hub.cover_shares(fx)
    googl = research.inputs("GOOGL", {"company_name": fx["entity"], "currency": "USD"},
                            {"quarters": rows, "schema": intel_hub.QUARTERS_SCHEMA}, None,
                            today=TODAY, bars=fx["bars"])
    assert googl["shares"] == goog["shares"] == REFERENCE["GOOG"][3]
    assert "all classes" in goog["share_source"].lower() or goog["share_basis_verified"]
    a, b = iv.calculate(goog, 300.0), iv.calculate(googl, 300.0)
    assert a["scenarios"]["base"]["value"] == pytest.approx(b["scenarios"]["base"]["value"])


def test_googl_without_the_listing_bars_is_not_verified():
    fx = FIXTURES["GOOG"]          # GOOG bars offered for GOOGL: wrong listing, so no verified basis
    rows = intel_hub.build_quarters(fx, fx["cik"])
    rows[-1]["cover_shares"] = intel_hub.cover_shares(fx)
    data = research.inputs("GOOGL", {"company_name": fx["entity"]},
                           {"quarters": rows, "schema": intel_hub.QUARTERS_SCHEMA}, None,
                           today=TODAY, bars=fx["bars"])
    assert not data["share_basis_verified"]


def test_klac_split_scales_shares_to_the_post_split_count():
    splits = FIXTURES["KLAC"]["bars"]["splits"]
    assert splits and splits[0]["numerator"] / splits[0]["denominator"] == 10
    _, data = filed_data("KLAC")
    assert data["shares"] == REFERENCE["KLAC"][3]
    assert data["shares"] > 1e9                                 # not the pre-split ~131M
    eps = data["ttm_eps"]
    if eps:
        assert eps == pytest.approx(data["earnings"] / data["shares"], rel=.10)


@pytest.mark.parametrize("ticker", FILED)
def test_diluted_shares_are_used_when_aligned(ticker):
    _, data = filed_data(ticker)
    dil = data.get("reported_diluted_shares")
    cur = data.get("reported_current_shares")
    if dil and cur and .90 <= dil / cur <= 1.25:
        assert data["shares"] >= min(dil, cur)


# ── Model routing ───────────────────────────────────────────────────────────

@pytest.mark.parametrize("ticker", FILED)
def test_filed_companies_route_to_an_operating_model(ticker):
    _, data = filed_data(ticker)
    p = vr.profile(ticker, fund_from(ticker, data))
    r = vr.roles(p)
    assert p["kind"] not in ("bank", "insurer", "financial", "etf")
    assert r["etf"][0] == "na" and r["ptbv"][0] != "primary"
    assert data["method"] == "fcff"
    if p["profitable"]:
        assert r["dcf"][0] == "primary"
    else:
        assert r["dcf"][0] == "cross" and r["scenarios"][0] == "primary"
    if ticker in ("NVDA", "KLAC"):
        assert p["kind"] == "semis"


@pytest.mark.parametrize("ticker,industry", [("MS", "Capital Markets"), ("AXP", "Credit Services")])
def test_financials_never_get_a_corporate_dcf(ticker, industry):
    fund = {"sector": "Financial Services", "industry": industry}       # routing stub, no figures
    p = vr.profile(ticker, fund)
    r = vr.roles(p)
    assert p["kind"] in ("bank", "financial")
    assert r["dcf"][0] == "na"
    assert r["residual_income"][0] == "primary"
    assert r["ptbv"][0] in ("primary", "cross")
    out = vr.build(ticker, fund, price=100.0)
    assert next(row for row in out["rows"] if row["key"] == "dcf")["role"] == "na"


@pytest.mark.parametrize("ticker,sector,industry,kind", [
    ("MFGX", "Industrials", "Farm & Heavy Construction Machinery", "cyclical"),
    ("ADSK", "Technology", "Software - Application", "saas"),
])
def test_operating_companies_keep_the_dcf(ticker, sector, industry, kind):
    fund = {"sector": sector, "industry": industry}
    p = vr.profile(ticker, fund)
    assert p["kind"] not in ("bank", "insurer", "financial", "etf")
    if kind:
        assert p["kind"] == kind
    assert vr.roles(p)["dcf"][0] in ("primary", "cross")


def test_deere_lending_arm_uses_equity_in_both_model_and_thesis():
    fund = {"sector": "Industrials", "industry": "Farm & Heavy Construction Machinery"}
    inputs = research.inputs("DE", fund, {}, None, today=TODAY)
    profile = vr.profile("DE", fund)
    assert inputs["method"] == profile["method"] == "residual_income"
    assert profile["kind"] == "cyclical" and profile["captive"]
    assert vr.roles(profile)["residual_income"][0] == "primary"
    assert vr.roles(profile)["dcf"][0] == "na"


def test_hack_is_valued_only_through_its_holdings():
    p = vr.profile("HACK", {"industry": "Exchange Traded Fund"})
    r = vr.roles(p)
    assert p["kind"] == "etf"
    assert [k for k, (role, _) in r.items() if role != "na"] == ["etf"]
    out = vr.build("HACK", {"industry": "Exchange Traded Fund"}, price=70.0)
    row = next(x for x in out["rows"] if x["key"] == "etf")
    assert row.get("value") is None                                # no holdings file, no number


# ── Confidence gate and zone boundaries ─────────────────────────────────────

@pytest.mark.parametrize("ticker", FILED)
def test_zone_boundaries_on_each_filed_model(ticker):
    _, data = filed_data(ticker)
    model = iv.calculate(data, 100.0)
    value = model["scenarios"]["base"]["value"]
    assert value and value > 0
    z = iv.zones()
    ranges = iv.zone_ranges(value, z)
    assert [r["label"] for r in ranges] == list(iv.ZONE_CLASSES)
    assert ranges[0]["from"] == 0 and ranges[-1]["to"] is None
    for lo, hi in zip(ranges, ranges[1:]):
        assert lo["to"] == pytest.approx(hi["from"])               # contiguous, no gaps
    expect = [value * .70, value * .80, value * .90, value * 1.10, value * 1.30]
    for r, cut in zip(ranges, expect):
        assert r["to"] == pytest.approx(cut)
        # A price exactly on a boundary belongs to the cheaper zone.
        assert iv.classify(cut, value, z)["class"] == r["label"]
        nxt = iv.ZONE_CLASSES[iv.ZONE_CLASSES.index(r["label"]) + 1]
        assert iv.classify(cut * 1.0001, value, z)["class"] == nxt
    mid = iv.classify(value * .85, value, z)
    assert mid["class"] == "Gradual accumulation" and mid["margin_of_safety"] == pytest.approx(.15)


@pytest.mark.parametrize("ticker", FILED)
def test_low_confidence_models_expose_no_zone(ticker):
    _, data = filed_data(ticker)
    model = research.result(data, {"price": 100.0, "current": True})
    level = model["confidence"]["level"]
    assert level in ("low", "medium", "high")
    comparison = model["scenarios"]["base"]["market_comparison"]["class"]
    if level == "low":
        assert comparison is None
    else:
        assert comparison in iv.ZONE_CLASSES
