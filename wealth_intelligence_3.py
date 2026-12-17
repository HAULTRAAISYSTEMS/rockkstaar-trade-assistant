"""Evidence-first intelligence for Discover, Verify and M.C.F.F.

This module never changes existing M.C.F.F. scoring or generates buy signals.
"""
from datetime import date


def assess(contract):
    metrics = contract.get("metrics") or {}
    derived = contract.get("derived_metrics") or {}
    issues, positives, risks = [], [], []
    if not contract.get("ok"):
        return {"eligible": False, "integrity": "unavailable", "issues": ["SEC issuer evidence unavailable"],
                "discover": [], "verify": [], "mcff": {"eligible": False, "evidence": [], "risks": []}}
    import industry_rubric
    profile = contract.get("industry_rubric") or industry_rubric.profile(contract)
    kind = profile["kind"]
    skips = industry_rubric.SKIPS.get(kind, set()) | industry_rubric.bt.SKIP.get(
        "bank" if kind == "capital_markets" else kind, set())
    essential = ("revenue", "net_income", "assets", "liabilities")
    if kind not in industry_rubric.FINANCIAL:
        essential += ("operating_cash_flow",)
    for rule in profile["required"]:
        for field in industry_rubric.METRICS[rule][1]:
            if field not in essential:
                essential += (field,)
    if profile["required"]:
        issues.append("Full annual industry rubric requires the reconciled Fundamentals scorecard")
    if kind == "unsupported":
        issues.append("Non-operating security: operating company scoring is not applicable")
    for key in essential:
        row = metrics.get(key) or {}
        if row.get("status") != "reported":
            issues.append(key + ": missing verified SEC fact")
        elif (row.get("freshness") or {}).get("status") in ("stale", "invalid", "unknown"):
            issues.append(key + ": filing freshness not confirmed")
        if row.get("warning"):
            issues.append(key + ": " + row["warning"])
    for key, criterion in (("free_cash_flow", "fcf_positive"), ("gross_margin_pct", "gross_margin"),
                           ("operating_margin_pct", "operating_margin"), ("net_margin_pct", "net_margin")):
        if criterion in skips:
            continue
        row = derived.get(key) or {}
        if row.get("status") != "calculated":
            issues.append(key + ": cannot calculate with matching reporting periods")
            continue
        value = row["value"]
        label = key.replace("_", " ")
        if value < 0:
            risks.append(label + " is negative (" + str(value) + ")")
        else:
            positives.append(label + " is nonnegative (" + str(value) + ")")
    debt = derived.get("identified_debt_components") or {}
    if kind not in industry_rubric.FINANCIAL and debt.get("status") != "calculated":
        issues.append("Debt components incomplete; total debt cannot be verified")
    roic = derived.get("roic_proxy_pct") or {}
    if "roic" not in skips and roic.get("status") != "calculated":
        issues.append("ROIC proxy unavailable or missing required inputs")
    integrity = "complete" if not issues else "partial"
    # Discover observations are not screens or rankings until coverage is sufficient.
    eligible = not issues
    return {
        "eligible": eligible, "integrity": integrity, "issues": issues, "industry_rubric": profile,
        "discover": positives if eligible else [],
        "verify": [{"type": "risk", "text": x} for x in risks] +
                  [{"type": "data_gap", "text": x} for x in issues],
        "mcff": {"eligible": eligible, "evidence": positives if eligible else [],
                 "risks": risks, "note": "Supplemental SEC observations only; existing M.C.F.F. score is unchanged"},
        "scoring_eligible": False,
    }
