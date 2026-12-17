"""Deterministic SEC financial explanations grounded in comparable filing facts.

No LLM guesses, unsupported causal attribution, or investment scores.
"""
from wealth_sec_periods import BALANCE_METRICS, select_rows, previous_row


def compare_periods(facts, *, today=None):
    comparisons = {}
    for metric, entries in (facts or {}).items():
        rows = select_rows(metric, entries, today)
        if not rows:
            continue
        latest = rows[0]
        previous = previous_row(metric, rows)
        if previous is None:
            comparisons[metric] = {"status": "not_comparable", "latest": latest,
                                   "reason": "No matching source tag, units and reporting duration"}
            continue
        if previous["value"] == 0:
            comparisons[metric] = {"status": "not_comparable", "latest": latest,
                                   "reason": "Prior period value is zero"}
            continue
        delta = latest["value"]-previous["value"]
        pct = round(delta/abs(previous["value"])*100, 2)
        comparisons[metric] = {"status": "comparable", "latest": latest, "previous": previous,
                               "delta": delta, "change_pct": pct,
                               "comparison": "reported balance comparison" if metric in BALANCE_METRICS else "same-duration reported periods"}
    return comparisons


def explain_changes(comparisons):
    """Evidence-only narrative. An observed correlation is not a cause."""
    output = []
    for metric, row in comparisons.items():
        if row["status"] != "comparable":
            output.append({"metric": metric, "text": "A reliable period comparison is unavailable.",
                           "reason": row["reason"], "evidence": [row["latest"]]})
            continue
        direction = "increased" if row["delta"] > 0 else "decreased" if row["delta"] < 0 else "was unchanged"
        output.append({"metric": metric,
                       "text": f"{metric.replace('_', ' ').capitalize()} {direction} by {abs(row['change_pct']):.2f}% across the selected reported periods. The filings establish the change, not its cause.",
                       "evidence": [row["latest"], row["previous"]],
                       "change_pct": row["change_pct"]})
    return {"explanations": output, "causal_claims_verified": False,
            "mcff_scoring_enabled": False,
            "warning": "No causal explanation or valuation score is inferred from SEC facts alone."}
