"""Versioned operating-company checks shared by the financial research surfaces.

These are transparent research thresholds, not sector averages or predictions.
All extra metrics use annual, aligned statement inputs. Missing required inputs
withhold eligibility; they never receive zero points or full credit.
"""
from __future__ import annotations

from mcff_policy import number, day
from mcff_periods import years_between
import business_type as bt

VERSION = "3.0.0"
FINANCIAL = {"bank", "capital_markets", "insurer"}
SKIPS = {
    "capital_markets": bt.SKIP["bank"] | {"operating_margin"},
    "insurer": {"fcf_positive", "fcf_vs_net_income", "ocf_trend", "debt_financing"},
    "reit": {"current_ratio", "debt_to_equity", "goodwill_ratio", "fcf_positive",
             "fcf_vs_net_income", "capex_ratio", "debt_financing", "roic", "moat", "eps_growth"},
    "utility": {"fcf_positive", "fcf_vs_net_income", "capex_ratio", "debt_financing", "current_ratio"},
    "semis": {"capex_ratio"},
    "software": {"capex_ratio"},
    "healthcare": {"capex_ratio"},
    "biotech": {"revenue_growth", "gross_margin", "operating_margin", "net_margin",
                "eps_growth", "fcf_positive", "fcf_vs_net_income", "ocf_trend",
                "capex_ratio", "roe", "roic", "moat"},
    "cyclical": {"capex_ratio"},
    "retail": set(),
    "unsupported": set(),
}
FLAG_OFF = {
    "capital_markets": bt.FLAGS_OFF["bank"],
    "insurer": {"income_positive_fcf_negative"},
    "reit": {"income_positive_fcf_negative", "current_ratio_below_1", "goodwill_over_30pct"},
    "utility": {"income_positive_fcf_negative", "current_ratio_below_1"},
}
# Map SEC concepts to annual raw fields. Use exact, named lines; no estimated
# FFO, regulatory capital or subscription revenue from generic accounting data.
EXTRA_TAGS = {
    # Gross interest on borrowings only. Net interest (income less expense) is a different number and is not accepted.
    "interest_expense": ("InterestExpenseNonOperating", "InterestExpense", "InterestExpenseBorrowings",
                         "InterestExpenseDebt", "InterestAndDebtExpense", "InterestExpenseLongTermDebt"),
    "inventory": ("InventoryNet", "Inventories"),
    "research_expense": ("ResearchAndDevelopmentExpense", "ResearchAndDevelopmentExpenseExcludingAcquiredInProcessCost"),
    "insurance_premiums": ("PremiumsEarnedNet", "PremiumsEarnedNetPropertyAndCasualty"),
    "insurance_claims": ("PolicyholderBenefitsAndClaimsIncurredNet", "LossesAndLossAdjustmentExpense"),
}

# key, label, input fields, points, comparison, pass bar, partial bar, unit
# All ratios use decimals. None requires an explicit sourced disclosure.
METRICS = {
    "capital_cushion": ("Equity / assets (accounting cushion, not CET1)", ("stockholders_equity","assets"), 3, "min", .07, .04, "%"),
    "bank_efficiency": ("Noninterest expense / revenue", ("noninterest_expense","revenue"), 2, "max", .65, .80, "%"),
    "credit_cost": ("Credit provisions / revenue", ("credit_provision","revenue"), 2, "max", .10, .20, "%"),
    "interest_cover": ("Operating income / interest expense", ("operating_income","interest_expense"), 3, "min", 3, 1.5, "x"),
    "cash_margin": ("Operating cash flow / revenue", ("operating_cash_flow","revenue"), 3, "min", .10, .03, "%"),
    "midcycle_profit": ("Positive operating income in three consecutive fiscal years", ("operating_income",), 3, "min", 3, 2, "years"),
    "growth_profit": ("Revenue growth + operating margin (Rule of 40 proxy)", ("revenue","operating_income"), 3, "min", .40, .20, "%"),
    "sbc_burden": ("Stock compensation / revenue", ("stock_comp","revenue"), 2, "max", .10, .20, "%"),
    "inventory_growth": ("Inventory growth minus revenue growth", ("inventory","revenue"), 2, "max", .10, .20, "%"),
    "cash_runway": ("Cash / annual operating cash burn (years)", ("cash","operating_cash_flow"), 3, "min", 2, 1, "years"),
    "claims_ratio": ("Claims / earned premiums (P&C proxy)", ("insurance_claims","insurance_premiums"), 2, "max", .75, .90, "%"),
    "reported_ffo": ("Reported Nareit FFO attributable to common holders", ("ffo_common",), 3, "min", 0, None, "money"),
}
REQUIRED = {
    "bank": ("capital_cushion","bank_efficiency","credit_cost"),
    "capital_markets": ("capital_cushion","bank_efficiency"),
    "insurer": ("capital_cushion",),
    "reit": ("reported_ffo","interest_cover"),
    "utility": ("interest_cover","cash_margin"),
    "semis": ("midcycle_profit","cash_margin"),
    "software": ("growth_profit","sbc_burden"),
    "healthcare": ("cash_margin","midcycle_profit"),
    "biotech": ("cash_runway",),
    "cyclical": ("midcycle_profit","interest_cover"),
    "retail": ("inventory_growth","cash_margin"),
    "payments": (), "captive": (), "standard": (), "unsupported": (),
}
LABELS = {"capital_markets":"Capital markets", "bank":"Bank / lender", "insurer":"Insurance",
          "reit":"Real estate investment trust", "utility":"Utility", "semis":"Semiconductor",
          "software":"Software", "healthcare":"Healthcare", "biotech":"Loss-making biotech",
          "cyclical":"Cyclical industrial / commodity", "retail":"Retail / consumer staples",
          "payments":"Payments network", "captive":"Industrial with captive financing",
          "standard":"General operating company", "unsupported":"Non-operating security"}


def classify(data, ticker=None):
    d = data or {}
    cached = d.get("industry_rubric") or {}
    if cached.get("version") == VERSION and cached.get("kind") in LABELS:
        return cached["kind"]
    t = ticker or d.get("ticker") or ""
    profile = d.get("issuer_profile") or {}
    text = " ".join(str(x or "") for x in (d.get("sector"), d.get("industry"),
                    profile.get("sic_description"), d.get("asset_type"))).lower()
    if d.get("is_etf") or str(d.get("security_type") or "").lower() in ("etf","fund","unsupported") or any(
            x in text for x in ("exchange traded fund","exchange-traded fund","mutual fund","blank checks")) or "etf" in text.split():
        return "unsupported"
    base = d.get("business_type") or bt.classify(t, d.get("sector"), d.get("industry"), d.get("_hints"))
    if base in ("payments","captive"):
        return base
    if "reit" in text or "real estate investment trust" in text:
        return "reit"
    if any(s in text for s in ("capital markets","investment banking","security brokers","securities broker",
                               "asset management","brokerage")):
        return "capital_markets"
    if base in ("bank","insurer"):
        return base
    if any(s in text for s in ("commercial bank","national commercial bank","savings institution","credit services","consumer finance")):
        return "bank"
    if "insurance" in text:
        return "insurer"
    if any(s in text for s in ("utility","utilities","electric services","electric power","gas distribution","water supply")):
        return "utility"
    if "semiconductor" in text:
        return "semis"
    if any(s in text for s in ("software","saas","prepackaged software")):
        return "software"
    if any(s in text for s in ("healthcare","health care","pharmaceutical","biotech","biological products",
                              "medical device","surgical","medical instruments","drug manufacturer")):
        hist = d.get("history") or d.get("business_history") or []
        ni = _value(d, "net_income")
        ocf = _value(d, "operating_cash_flow")
        if ni is None and hist:
            ni = number(hist[0].get("net_income_num", hist[0].get("net_income")))
        if ocf is None and hist:
            ocf = number(hist[0].get("cfo_num", hist[0].get("cfo")))
        if ("biotech" in text or "biological products" in text) and ni is not None and ni < 0 and ocf is not None and ocf < 0:
            return "biotech"
        return "healthcare"
    if any(s in text for s in ("retail","grocery","department store","consumer staples")):
        return "retail"
    if any(s in text for s in ("auto manufacturer","steel","chemical","oil & gas","oil and gas","mining",
                              "airline","homebuilder","trucking","industrial machinery","construction machinery")):
        return "cyclical"
    return "standard"


def profile(raw):
    kind = classify(raw)
    required = list(REQUIRED[kind])
    text = " ".join(str(x or "") for x in (raw.get("industry"), (raw.get("issuer_profile") or {}).get("sic_description"))).lower()
    if kind == "insurer" and any(x in text for x in ("property","casualty","p&c")):
        required.append("claims_ratio")
    return {"version": VERSION, "kind": kind, "label": LABELS[kind], "required": required,
            "classification": {"sector": raw.get("sector"), "industry": raw.get("industry"),
                               "issuer_profile": raw.get("issuer_profile")},
            "policy": "Annual industry checks. Missing required metrics withhold investment eligibility."}


def _value(raw, field, offset=0):
    field = {"stockholders_equity":"total_equity","assets":"total_assets"}.get(field, field)
    vals = raw.get(field) or []
    return number(vals[offset]) if isinstance(vals, (list, tuple)) and offset < len(vals) else None


def evaluate(key, raw):
    label, fields, points, op, bar, partial, unit = METRICS[key]
    ends = raw.get("fiscal_period_ends") or []
    n = 3 if key == "midcycle_profit" else 2 if key in ("growth_profit","inventory_growth") else 1
    if len(ends) < n or any(not day(x) for x in ends[:n]) or any(
            years_between({"period_end": a},{"period_end": b}) != 1 for a,b in zip(ends[:n],ends[1:n])):
        val = None
    else:
        vals = [_value(raw, f) for f in fields]
        val = None
        if all(x is not None for x in vals):
            if key == "midcycle_profit":
                trail = [_value(raw, fields[0], i) for i in range(3)]
                if all(x is not None for x in trail):
                    val = sum(x > 0 for x in trail)
            elif key == "growth_profit":
                prior = _value(raw, "revenue", 1)
                if vals[0] > 0 and prior is not None and prior > 0:
                    val = vals[0]/prior - 1 + vals[1]/vals[0]
            elif key == "inventory_growth":
                a,b = _value(raw,"inventory",1),_value(raw,"revenue",1)
                if a and a > 0 and b and b > 0 and vals[0] >= 0 and vals[1] > 0:
                    val = vals[0]/a - vals[1]/b
            elif key == "cash_runway":
                if vals[0] >= 0 and vals[1] < 0:
                    val = vals[0]/abs(vals[1])
            elif key == "reported_ffo":
                val = vals[0] if raw.get("ffo_common_verified") is True else None
            elif vals[1] > 0 and (key not in ("capital_cushion", "bank_efficiency", "sbc_burden", "claims_ratio") or vals[0] >= 0):
                val = vals[0]/vals[1]
    passed = None
    if val is not None:
        good = val >= bar - 1e-12 if op == "min" else val <= bar + 1e-12
        if key == "reported_ffo":
            good = val > 0
        near = partial is not None and (val >= partial - 1e-12 if op == "min" else val <= partial + 1e-12)
        passed = True if good else .5 if near else False
    fmt = "N/A" if val is None else f"{val:.1%}" if unit == "%" else f"{val:,.2f} {unit}"
    return {"key":key,"label":label,"points":points,"condition":passed,"display_value":fmt,
            "metadata":{"raw_value":val,"unit":"ratio" if unit in ("%","x") else unit,
                        "period_end":ends[0] if ends else None,"period_label":"Annual","period_kind":"FY",
                        "source_endpoint":"annual","inputs":list(fields),"required":True,
                        "rule":{"comparison":op,"pass":bar,"partial":partial,"max_points":points}}}


def summary(profile, sections, reconciliation):
    rows = [r for s in sections for r in s["rows"] if not r.get("not_used")]
    by_key = {r["key"]:r for r in rows}
    required = profile["required"]
    missing = [k for k in required if by_key.get(k,{}).get("passed") is None]
    blocked = sorted(set(reconciliation.get("blocked_rows") or []))
    # A required metric must be supported by actual reported inputs before it
    # can authorize an entry; vendor estimates remain visible for research.
    unverified = [k for k in required if k not in missing and
                  (by_key[k].get("metadata") or {}).get("evidence_status") not in ("VERIFIED","DERIVED")]
    possible = sum(r["points"] for r in rows)
    scored = sum(r["avail"] for r in rows)
    earned = sum(r["earned"] for r in rows)
    return {**profile,"earned":earned,"available_points":scored,"possible_points":possible,
            "coverage":scored/possible if possible else 0,
            "score_percent":round(earned/scored*100,1) if scored else None,
            "missing_required":missing,"unverified_required":unverified,"blocked_rows":blocked,
            "blocked_reasons":{k:v for k,v in (reconciliation.get("blocked_reasons") or {}).items() if k in blocked},
            "eligible":profile["kind"] != "unsupported" and bool(scored) and scored/possible >= .6
                       and not (missing or unverified or blocked)}
