"""The spec's ten tickers through the same engine.

TSLA, NVDA, KLAC, GOOG and PLTR run on real SEC filings saved in tests/fixtures. GEV, DE, MS, AXP
and ADSK have no saved filing (the build sandbox cannot reach SEC), so they run on SYNTHETIC inputs
shaped like an industrial, a bank and a software company. Those prove the sector method works end to end; they say
nothing about the real companies' values. Validate the real ones on the deployed app.
"""
import copy

import pytest

import buy_decision as bd
import intrinsic_research as research
from test_valuation_filing_regression import filed_data

REAL = ("TSLA", "NVDA", "KLAC", "GOOG", "PLTR")
ZONE_ORDER = list(bd.ZONES)


def _base():
    return copy.deepcopy(filed_data("NVDA")[1])


def industrial(rev, op_margin, fcf_margin, growths, shares, cash, debt):
    d = _base()
    # The copied NVDA filing carries $24B of investments and its own interest figures: remove them so only the
    # numbers passed in describe this synthetic company.
    d.update(short_term_investments=None, bridge_investments=None, after_tax_investment_interest=None,
             finance_lease_debt=None, minority_claims=None, sbc=rev * .02, after_tax_interest=debt * .04 * .79, interest=debt * .04)
    d.update(revenue=rev, operating_margin=op_margin, normalized_operating_margin=op_margin, operating_income=rev * op_margin,
             fcf=rev * fcf_margin, fcff=rev * fcf_margin, fcff_before_sbc=rev * fcf_margin * 1.05, cfo=rev * (fcf_margin + .03),
             capex=rev * .03, shares=shares, reported_current_shares=shares, reported_diluted_shares=shares, cash=cash, debt=debt,
             revenue_growth=growths[0], revenue_growths=growths, initial_margin=fcf_margin, earnings=rev * op_margin * .8,
             equity=rev * .8, dividends=None, ttm_eps=rev * op_margin * .8 / shares, company="SYNTHETIC")
    return d


def bank(equity, roe, shares, payout, growths):
    d = _base()
    earn = equity * roe
    d.update(short_term_investments=None, bridge_investments=None, after_tax_investment_interest=None,
             finance_lease_debt=None, minority_claims=None, operating_margin=None, normalized_operating_margin=None,
             operating_income=None, revenue_growth=growths[0], revenue_growths=growths, fcf=None, fcff=None,
             fcff_before_sbc=None, cfo=None, capex=None, initial_margin=None, sbc=None,
             method="residual_income", method_label="Residual income", equity=equity, roe=roe, earnings=earn,
             dividends=earn * payout, shares=shares, reported_current_shares=shares, reported_diluted_shares=shares,
             equity_growths=growths, ttm_eps=earn / shares, revenue=earn * 3, cash=None, debt=None, beta=1.1, company="SYNTHETIC BANK")
    return d


SYNTHETIC = {
    "GEV": lambda: industrial(38e9, .10, .09, [.12, .15, .10, .08], 275e6, 8e9, 3e9),
    "DE": lambda: industrial(52e9, .17, .08, [.02, -.05, .04, .06], 270e6, 8e9, 60e9),
    "ADSK": lambda: industrial(7.0e9, .26, .30, [.12, .11, .10, .13], 215e6, 2.5e9, 2.3e9),
    "MS": lambda: bank(110e9, .13, 1.6e9, .45, [.06, .05, .07, .04]),
    "AXP": lambda: bank(30e9, .32, 0.7e9, .20, [.08, .07, .09, .06]),
}


def point_for(data, mult=None, price=None, **kw):
    model = research.result(data, {"price": 100.0, "current": True})
    base = model["scenarios"]["base"]["value"]
    full = {"inputs": data, "assumptions": model["defaults"], "terminal_share": model["scenarios"]["base"]["terminal_share"]}
    px = price if price is not None else base * mult
    p = {"value": base, "price": px, "method": data["method"], "assumptions": model["defaults"],
         "confidence": {"level": "high", "reasons": []}, "quality": "Qualifies", "decision_current": True,
         "bear": model["scenarios"]["bear"]["value"], "bull": model["scenarios"]["bull"]["value"], "price_as_of": "2026-12-12", **kw}
    return p, full, base


def case(ticker):
    return filed_data(ticker)[1] if ticker in REAL else SYNTHETIC[ticker]()


ALL = REAL + tuple(SYNTHETIC)


@pytest.mark.parametrize("ticker", ALL)
def test_every_spec_ticker_gets_a_projection_based_decision(ticker):
    p, full, base = point_for(case(ticker), 0.8)
    d = bd.decide(point=p, full=full)
    assert d["verdict"] in bd.ZONES and d["return_basis"] == "projection", (ticker, d["verdict"])
    assert d["expected"] is not None and d["expected_10y"] is not None
    assert d["blended"] and d["methods"][0]["value"] == pytest.approx(base)
    fair = sum(m["weight"] * m["value"] for m in d["methods"])
    assert d["projection"]["available"] and d["fair_value"] == pytest.approx(fair)
    assert d["discounted_buy"] == pytest.approx(fair * (1 - d["margin_of_safety_target"]), rel=1e-9)
    assert d["mos"] == pytest.approx(1 - d["price"] / fair, rel=1e-9)             # margin of safety uses the same fair value


@pytest.mark.parametrize("ticker", ALL)
def test_a_higher_price_never_earns_a_better_zone_or_return(ticker):
    """Same business, higher price: the fair-value lens must fall at every step, and so must the final return and zone.

    The final return is also held to it, except where net cash is a big share of the price: idle cash earns 0% in the
    strict lens, so a price barely above net cash genuinely returns less per dollar. Those points are left out.
    """
    data = case(ticker)
    fair_rets, rets, zones = [], [], []
    for m in (0.4, 0.6, 0.8, 1.0, 1.3, 2.0):
        p, full, _ = point_for(data, m)
        d = bd.decide(point=p, full=full)
        fair_rets.append(d["projection"]["returns"][5]["fair"])
        model = d["projection"]["model"]
        cash_share = max(0.0, model["bridge"]) / (d["price"] * model["shares"])
        if cash_share < 0.25:
            rets.append(d["expected"]); zones.append(ZONE_ORDER.index(d["verdict"]))
    assert all(a > b for a, b in zip(fair_rets, fair_rets[1:])), (ticker, fair_rets)
    assert all(a >= b - 1e-9 for a, b in zip(rets, rets[1:])), (ticker, rets)
    assert all(a <= b for a, b in zip(zones, zones[1:])), (ticker, zones)


@pytest.mark.parametrize("ticker", ALL)
def test_a_failed_mcff_check_blocks_every_zone_whatever_the_price(ticker):
    p, full, _ = point_for(case(ticker), 0.3, quality="Does not qualify")
    d = bd.decide(point=p, full=full)
    assert d["verdict"] == "quality" and d["thesis_compromised"] is True


@pytest.mark.parametrize("ticker", ALL)
def test_buying_at_the_entry_price_returns_the_target(ticker):
    p, full, _ = point_for(case(ticker), 0.8)
    entry = bd.decide(point=p, full=full)["entry_20"]
    if not entry:
        pytest.skip("the strict test finds no price that clears 20% for this model")
    again = bd.decide(point={**p, "price": entry}, full=full)
    assert again["expected"] == pytest.approx(bd.ENTRY_TARGET, abs=2e-3)


@pytest.mark.parametrize("ticker", ALL)
def test_fair_value_discounted_price_and_required_return_stay_separate(ticker):
    data = case(ticker)
    p, full, base = point_for(data, 0.8)
    a = bd.decide(point=p, full=full, margin_of_safety=0.10)
    b = bd.decide(point=p, full=full, margin_of_safety=0.40)
    assert a["methods"][0]["value"] == pytest.approx(base)
    assert a["fair_value"] == pytest.approx(b["fair_value"])   # the margin never moves fair value
    assert a["discounted_buy"] > b["discounted_buy"]
    assert a["entry_20"] == pytest.approx(b["entry_20"])                          # nor does it move the 20% entry price


@pytest.mark.parametrize("ticker", ALL)
def test_reverse_valuation_and_reachability_run_or_say_why_not(ticker):
    import thesis_view
    from test_reachability import bars_from, walk
    p, full, _ = point_for(case(ticker), 1.0)
    d = bd.decide(point=p, full=full)
    out = thesis_view.extras(d, full=full, bars=bars_from(walk(1800, start=50.0)), data=full["inputs"], price=d["price"])
    assert out["reach"]["available"] and out["reverse"]["available"]
    rv = out["reverse"]
    if rv["growth"]["required"] is None:
        assert rv["growth"]["note"] and rv["classification"] is None        # says why: no invented classification
    else:
        assert rv["classification"]["label"]


def test_the_banks_use_residual_income_and_industrials_use_enterprise_dcf():
    assert case("MS")["method"] == case("AXP")["method"] == "residual_income"
    assert {case(t)["method"] for t in ("GEV", "DE", "ADSK", "NVDA", "KLAC", "GOOG", "PLTR", "TSLA")} == {"fcff"}


def test_no_company_price_is_hardcoded_in_the_valuation_code():
    import pathlib, re
    for f in ("buy_decision.py", "future_projection.py", "reachability.py", "reverse_valuation.py", "thesis_view.py", "thesis_change.py"):
        text = pathlib.Path(f).read_text()
        assert not re.search(r"\b(TSLA|NVDA|KLAC|GOOG|PLTR)\b.{0,40}\b\d{2,4}\.\d{2}\b", text), f


def test_a_price_below_net_cash_gets_no_free_pass_from_the_no_rerating_lens():
    """Below net cash the market values operations at nothing; the strict lens must still return a number."""
    import future_projection as fp
    p, full, base = point_for(case("TSLA"), 1.0)
    d = bd.decide(point=p, full=full)
    model = d["projection"]["model"]
    cash_per_share = model["bridge"] / model["shares"]
    assert cash_per_share > 0
    cheap = cash_per_share * 0.5
    assert fp.return_at(model, cheap, 5, lens="multiple") is not None
    # Round trip: the entry price for any target in this region returns exactly that target.
    price = fp.price_for_return(model, 0.0, 5, lens="multiple")
    assert price is None or price == 0.0 or price == float("inf") or fp.return_at(model, price, 5, lens="multiple") == pytest.approx(0.0, abs=1e-6)
