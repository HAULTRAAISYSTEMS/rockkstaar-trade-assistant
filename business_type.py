"""What kind of business a company is, for grading it fairly.

The scorecard's checks assume a company that makes and sells things. Four
kinds of business break those assumptions:

  bank       Customer deposits are its raw material, not debt, so
             debt-to-equity, current ratio, cash-vs-debt, gross margin,
             free cash flow and ROIC say little. Judged on ROE, ROA and
             book value growth instead.
  insurer    Same balance-sheet problem (policy reserves look like debt);
             no gross margin. Judged on ROE and book value growth.
  payments   Card networks and processors hold customers' money while it
             settles, so the current ratio sits near 1; acquisitions leave
             large intangibles. Neither is an automatic fail here.
  captive    Industrial makers with a lending arm (John Deere Financial,
             Cat Financial): most of the debt backs customer loans, which
             inflates debt-to-equity and drags ROIC down.

Detection, most reliable first: the filing itself (deposits for banks,
earned premiums for insurers, from the SEC data the app already reads),
then the sector/industry text when a provider supplies it, then known
tickers. Anything else is "standard" and graded as before.
"""
from __future__ import annotations

PAYMENTS = {"V", "MA", "PYPL", "FI", "FISV", "FIS", "GPN", "XYZ", "SQ", "FOUR", "ADYEY", "WEX", "FLT", "CPAY", "TOST", "AFRM"}
CAPTIVE = {"DE", "CAT", "PCAR", "CNH", "AGCO", "F", "GM", "HOG", "TM", "HMC", "NAV", "OSK", "TEX"}
BANKS = {"JPM", "BAC", "WFC", "C", "GS", "MS", "USB", "PNC", "TFC", "COF", "SCHW", "BK", "STT", "MTB",
         "FITB", "HBAN", "RF", "KEY", "CFG", "ALLY", "SYF", "DFS", "AXP", "NU", "HDB", "IBN"}
INSURERS = {"BRK.B", "BRK-B", "BRK.A", "PGR", "TRV", "CB", "ALL", "AIG", "MET", "PRU", "AFL", "HIG",
            "CINF", "WRB", "MKL", "ERIE", "L", "GL", "LNC", "UNM", "PFG", "AIZ"}

LABELS = {"bank": "a bank", "insurer": "an insurer", "payments": "a payments network",
          "captive": "an industrial with a lending arm", "standard": None}

# Checks that do not describe the business: shown as "not used", never scored.
SKIP = {
    "bank": {"current_ratio", "debt_to_equity", "cash_covers_debt", "gross_margin", "fcf_positive",
             "fcf_vs_net_income", "ocf_trend", "capex_ratio", "debt_financing", "roic", "moat"},
    "insurer": {"current_ratio", "debt_to_equity", "cash_covers_debt", "gross_margin", "capex_ratio",
                "roic", "moat"},
    "payments": {"current_ratio"},
    "captive": {"debt_to_equity", "cash_covers_debt", "debt_financing", "roic", "moat"},
    "standard": set(),
}
# Red flags that are normal for the business, not warnings.
FLAGS_OFF = {
    "bank": {"current_ratio_below_1", "debt_growing_faster_than_revenue", "income_positive_fcf_negative"},
    "insurer": {"current_ratio_below_1", "debt_growing_faster_than_revenue"},
    "payments": {"current_ratio_below_1", "goodwill_over_30pct"},
    "captive": {"debt_growing_faster_than_revenue"},
    "standard": set(),
}
WHY = {
    "bank": "deposits are a bank's raw material, not debt",
    "insurer": "policy reserves are not debt, and insurers have no gross margin",
    "payments": "payment networks hold customer funds while they settle",
    "captive": "most of the debt funds customer loans through the lending arm",
}


def _text(*parts) -> str:
    return " ".join(str(p or "") for p in parts).lower()


def classify(ticker: str = "", sector: str | None = None, industry: str | None = None,
             hints: dict | None = None) -> str:
    t = (ticker or "").upper()
    h = hints or {}
    assets = h.get("total_assets") or 0
    deposits = h.get("deposits") or 0
    premiums = h.get("premiums") or 0
    text = _text(sector, industry).strip()
    if t in PAYMENTS or "payment" in text or "transaction processing" in text:
        return "payments"
    if t in CAPTIVE:
        return "captive"
    # Filing evidence first: a balance sheet that is mostly deposits is a bank.
    if assets and deposits and deposits / assets >= 0.25:
        return "bank"
    # Premiums make an insurer only when they are the business: a contractor or
    # retailer with a small in-house (captive) insurance unit books some
    # premiums too. Without industry text, premiums must be most of revenue.
    revenue = h.get("revenue") or 0
    material = premiums and premiums > 0 and (not revenue or premiums / revenue >= 0.5)
    if premiums and premiums > 0 and (t in INSURERS or "insurance" in text or (not text and material)):
        return "insurer"
    if "bank" in text or t in BANKS:
        return "bank"
    if "insurance" in text or t in INSURERS:
        return "insurer"
    return "standard"


def valuation_method(ticker, fund):
    """Shared routing for both the filing engine and the Thesis comparison table."""
    d = fund or {}
    industry = str(d.get("industry") or "").lower()
    sector = str(d.get("sector") or "").lower()
    text = f"{industry} {sector} {d.get('asset_type') or ''}".lower()
    import industry_rubric
    kind = industry_rubric.classify(d, ticker)
    if kind == "unsupported" or d.get("is_etf") or "etf" in text.split() or "exchange traded fund" in text or "exchange-traded fund" in text:
        return "unsupported"
    if kind == "reit" or "reit" in text or "real estate investment trust" in text:
        return "ddm"
    business = d.get("business_type") or classify(ticker, sector, industry)
    if kind in ("bank", "insurer", "capital_markets", "captive") or business in ("bank", "insurer", "captive"):
        return "residual_income"
    if business != "payments" and any(word in industry for word in (
            "capital markets", "brokerage", "asset management", "credit services",
            "investment banking", "consumer finance")):
        return "residual_income"
    return "fcff"
