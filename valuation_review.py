"""Read-only evidence for the decision card. Never promotes a scenario to a buy."""
import intrinsic_value as iv
from intrinsic_research import GATE_NAMES, qualification


def quality(evaluation):
    raw = (evaluation or {}).get("gates") or {}
    if not isinstance(raw, dict) or not raw:
        return None
    gates = [{"key": k, "name": name, "score": (raw.get(k) or {}).get("score"),
              "passed": (raw.get(k) or {}).get("passed")} for k, name in GATE_NAMES]
    status = qualification({g["key"]: g["passed"] for g in gates})
    if status == "Qualifies" and evaluation.get("status") == "INSUFFICIENT EVIDENCE":
        status = "Insufficient evidence"
    f = raw.get("financials") or {}
    return {"quality": status, "gates": gates, "financial": {
        "score": f.get("score"), "threshold": f.get("threshold"), "coverage": f.get("coverage"),
        "warnings": f.get("warnings") or [], "blocking": f.get("blocking_flags") or [],
        "misses": [row for row in f.get("evidence") or [] if row.get("passed") is False]}}


def audit(full, price):
    full = full or {}
    d = full.get("inputs") or {}
    base = (full.get("assumptions") or {}).get("base") or {}
    out = {"goal_exit": price * 1.20**5 if iv.positive(price) else None,
           "filed": d.get("filed"), "share_date": d.get("share_as_of"), "period": d.get("period_end"),
           "source": d.get("filing_url") if str(d.get("filing_url")).startswith("https://www.sec.gov/") else None}
    shares = iv.positive(d.get("shares"))
    if d.get("method") != "fcff" or d.get("missing") or not shares:
        return out
    out.update(revenue=iv.positive(d.get("revenue")), current=iv.positive(d.get("reported_current_shares")),
               diluted=iv.positive(d.get("reported_diluted_shares")), shares=shares,
               ending=iv.positive(d.get("period_end_shares")), corroborated=d.get("cover_matches_end"),
               aligned=d.get("diluted_basis_aligned"), terminal_share=iv.number(full.get("terminal_share")))
    out.update(cash=iv.number(d.get("cash")), debt=iv.number(d.get("debt")),
               investments=iv.number(d.get("bridge_investments")),
               unverified_securities=d.get("securities_checked") and d.get("short_term_investments") is None,
               investment_income_removed=d.get("after_tax_investment_interest") is not None,
               supplement=d.get("supplement_url") if str(d.get("supplement_url")).startswith("https://www.sec.gov/") else None)
    cycle = d.get("cycle") or {}
    quartiles = cycle.get("operating_quartiles") or []
    if (len(quartiles) == 3 and iv.number(quartiles[1]) is not None and iv.number(d.get("operating_margin")) is not None
            and iv.number(base.get("margin")) is not None):
        out.update(margin_years=len(cycle.get("years") or []), median_margin=quartiles[1],
                   trailing_margin=d["operating_margin"], target_margin=base["margin"])
    out.update(costs=full.get("capital_cost") or {}, discount=iv.number(base.get("discount")))
    disclosure = d.get("cash_disclosure")
    if disclosure:
        out.update(cash_disclosure=disclosure, cash=d["cash"], debt=d["debt"],
                   operating_income=d.get("operating_income"))
    fcf, sbc = iv.number(d.get("fcf")), iv.number(d.get("sbc"))
    if fcf is not None and sbc is not None:
        out.update(fcf=fcf, sbc=sbc, owner=fcf-sbc)
    if not base.get("terminal_roic") or not base.get("years") or full.get("version") != iv.VERSION:
        return out
    try:
        model = iv.project(d, base)
        if not model.get("value"):
            return out
        out.update(forecast=model["forecast_pv"]/shares, terminal=model["terminal_pv"]/shares,
                   bridge=(model["equity_value"]-model["enterprise_value"])/shares,
                   terminal_share=model["terminal_share"], total=model["value"])
        out["grid"] = []
        for dm in (-.03, 0, .03):
            margin = base["margin"] + dm
            cells = []
            for dr in (-.015, 0, .015):
                rate = base["discount"] + dr
                value = None
                if rate - base["terminal"] >= .01 and -.30 <= margin <= .75:
                    value = iv.project(d, dict(base, discount=rate, margin=margin)).get("value")
                cells.append({"rate": rate, "value": value})
            out["grid"].append({"margin": margin, "cells": cells})
    except (KeyError, ValueError, TypeError, ArithmeticError):
        # Partial legacy snapshots still have their original evidence.
        out.pop("grid", None)
    return out
