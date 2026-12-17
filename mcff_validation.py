"""Offline point-in-time replay and opt-in evidence shadow comparison.

No providers, trades, database writes or approval changes. Historical records
must be archived snapshots, not reconstructed from today's company facts.
"""
from datetime import date
import json
import os
import math

import mcff_policy as policy
import wealth_mcff as mc
import valuation_view as vv
import valuation_policy as vp
import financial_evidence as evidence

VERSION = "6.0.0"


def shadow(fund, fetched, event, research, point, active, *, today=None):
    """Compare the active decision with strict provenance on the same inputs."""
    strict = mc.attach_events(mc.financials_gate(fund, fetched_at=fetched,
                      evidence_mode="strict", today=today), event)
    result = vv.decision_zone(point, mc.evaluate(research, strict, price=(active.get("valuation") or {}).get("price"),
                              value_zone=None, today=today), today=today)
    a, b = active["gates"]["financials"], result["gates"]["financials"]
    return {"version": VERSION, "research_only": True,
            "active_status": active["status"], "strict_status": result["status"],
            "active_financial_pass": a["passed"], "strict_financial_pass": b["passed"],
            "active_score": a.get("score"), "strict_score": b.get("score"),
            "strict_note": b.get("note"), "strict_warnings": b.get("warnings") or [],
            "strict_blocked": (b.get("reconciliation") or {}).get("blocked_rows") or [],
            "differs": active["status"] != result["status"] or a["passed"] is not b["passed"]}


def enabled():
    return os.getenv("MCFF_VALIDATION_SHADOW", "0") == "1"


def _known(value, cutoff):
    d = policy.day(policy.fetched_day(value))
    return d is not None and d <= cutoff


def _snapshot_issues(snapshot, ticker, cutoff):
    """Check dates before evaluation. A later amendment cannot vote in an earlier replay."""
    if not snapshot:
        return ["missing archived snapshot"]
    errors = []
    captured = policy.day(policy.fetched_day(snapshot.get("captured_at")))
    if captured is not None and captured <= cutoff:
        cutoff = captured
    fund = snapshot.get("fund") or {}
    point = snapshot.get("point") or {}
    research = snapshot.get("research") or {}
    if fund.get("ticker") != ticker or point.get("ticker", ticker) != ticker:
        errors.append("security mismatch")
    for value in (snapshot.get("captured_at"), snapshot.get("fetched_at"),
                  point.get("price_as_of"), point.get("as_of")):
        if not _known(value, cutoff):
            errors.append("unknown or future snapshot date")
    if any(not _known(d, cutoff) for d in fund.get("fiscal_period_ends") or []):
        errors.append("unknown or future fiscal period")
    report = fund.get("reconciliation") or {}
    if report and report.get("security") != ticker:
        errors.append("reconciliation security mismatch")
    if report.get("latest_filed_at") and not _known(report["latest_filed_at"], cutoff):
        errors.append("future filing revision")
    for check in (report.get("metrics") or {}).values():
        obs = [check.get("selected")] + [c.get("observation") for c in check.get("comparisons") or []]
        for o in filter(None, obs):
            if any(not _known(o.get(k), cutoff) for k in ("period_end", "filed_at", "retrieved_at")):
                errors.append("unknown or future observation date")
    for sec in fund.get("sections") or []:
        for row in sec.get("rows") or []:
            m = row.get("metadata") or {}
            if any(m.get(k) and not _known(m[k], cutoff) for k in ("period_end", "period_start", "filed_at", "retrieved_at")):
                errors.append("future scorecard inputs")
    for gate in policy.JUDGED:
        r = research.get(gate) or {}
        if r.get("verified_on") and not _known(r["verified_on"], cutoff):
            errors.append("future investor review")
    event = snapshot.get("event")
    if event and not _known(event.get("date"), cutoff):
        errors.append("future event")
    return sorted(set(errors))


def reconcile_as_of(observations, cutoff):
    """Only observations known at the close of cutoff date, including retrieval."""
    if not isinstance(cutoff, date):
        raise ValueError("cutoff must be a date")
    known = [o for o in observations if all(_known(o.get(k), cutoff) for k in
                                          ("period_end", "filed_at", "retrieved_at"))]
    return evidence.reconcile(known, today=cutoff)


def _path(points, dates):
    """Explicit, common-date, total-return wealth index; zero after total loss is valid."""
    if not isinstance(points, list) or len(points) != len(dates):
        return None
    if any(not isinstance(p, dict) or p.get("date") != d for p, d in zip(points, dates)):
        return None
    values = [policy.number(p.get("total_return_index")) for p in points]
    if any(v is None or v < 0 for v in values) or not values or values[0] <= 0:
        return None
    # A zero terminal value cannot mysteriously revive without a new investment.
    if 0 in values and any(v != 0 for v in values[values.index(0):]):
        return None
    normalized = [v / values[0] for v in values]
    return normalized if all(math.isfinite(v) for v in normalized) else None


def _performance(paths, benchmark):
    if not paths or not benchmark or any(p is None for p in paths):
        return None
    # Equal-weight at entry, buy-and-hold thereafter; no periodic rebalancing.
    wealth = [sum(v)/len(paths) for v in zip(*paths)]
    def drawdown(series):
        peak, worst = 0.0, 0.0
        for v in series:
            peak = max(peak, v)
            worst = min(worst, v/peak - 1)
        return worst
    return {"total_return": wealth[-1]-1, "benchmark_total_return": benchmark[-1]-1,
            "excess_return": wealth[-1]-benchmark[-1], "max_drawdown": drawdown(wealth),
            "benchmark_max_drawdown": drawdown(benchmark)}


def replay(cohort):
    """One point-in-time cohort. Denominator includes all predeclared members.

    Expects independently reviewed eligibility labels and split/dividend-adjusted
    total-return paths from a historical provider, including delisting proceeds.
    No outcome imputation, no simulated trade fills, no annual-return guarantee.
    """
    cutoff = policy.day(cohort.get("as_of"))
    dates = cohort.get("outcome_dates") or []
    if not cutoff or len(dates) < 2 or any(not policy.day(d) for d in dates) or dates[0] != cutoff.isoformat() or dates != sorted(set(dates)):
        raise ValueError("require a common ordered outcome calendar starting at as_of")
    members = cohort.get("universe") or []
    cases = cohort.get("cases") or {}
    if not members or any(not isinstance(t, str) or not t for t in members) or len(members) != len(set(members)):
        raise ValueError("require a unique point-in-time universe manifest")
    if set(cases) - set(members):
        raise ValueError("case not in original universe")
    rows, outcomes = [], {}
    for ticker in members:
        case = cases.get(ticker) or {}
        snap = case.get("snapshot")
        issues = _snapshot_issues(snap, ticker, cutoff)
        row = {"ticker": ticker, "issues": issues, "status": "NOT EVALUATED", "score": None,
               "reviewed": isinstance(case.get("review_eligible"), bool), "false_favorable": None}
        if not issues:
            fund, point = snap["fund"], snap["point"]
            fin = mc.attach_events(mc.financials_gate(fund, fetched_at=snap["fetched_at"],
                                   evidence_mode="strict", today=cutoff), snap.get("event"))
            ev = vv.decision_zone(point, mc.evaluate(snap.get("research"), fin, price=point.get("price"),
                                                    value_zone=None, today=cutoff), today=cutoff)
            row.update(status=ev["status"], score=fin.get("score"),
                       false_favorable=(ev["status"] == "BUY ZONE" and not case["review_eligible"]) if row["reviewed"] else None)
        outcomes[ticker] = _path(case.get("outcome"), dates)
        row["outcome_available"] = outcomes[ticker] is not None
        rows.append(row)
    buys = [r for r in rows if r["status"] == "BUY ZONE"]
    reviewed_buys = [r for r in buys if r["reviewed"]]
    evaluated = [r for r in rows if not r["issues"]]
    return {"version": VERSION, "research_only": True, "as_of": cutoff.isoformat(),
            "universe_count": len(members), "evaluated_count": len(evaluated),
            "missing_or_invalid_count": len(rows)-len(evaluated), "buy_count": len(buys),
            "do_not_buy_count": sum(r["status"] == "DO NOT BUY" for r in rows),
            "insufficient_count": sum(r["status"] == mc.INSUFFICIENT for r in rows),
            "known_outcomes": sum(r["outcome_available"] for r in rows),
            "reviewed_buy_count": len(reviewed_buys),
            "false_favorable_rate": (sum(r["false_favorable"] for r in reviewed_buys)/len(reviewed_buys)) if reviewed_buys else None,
            "performance": _performance([outcomes[r["ticker"]] for r in buys], _path(cohort.get("benchmark"), dates)),
            "rows": rows}


def replay_series(cohorts):
    """Track score/decision stability between dates; outcomes stay cohort-specific."""
    reports = [replay(c) for c in cohorts]
    dates = [r["as_of"] for r in reports]
    if not dates or dates != sorted(set(dates)):
        raise ValueError("cohorts must be in unique chronological order")
    scores, comparisons, status_changes = [], 0, 0
    for a, b in zip(reports, reports[1:]):
        old = {r["ticker"]: r for r in a["rows"] if not r["issues"]}
        for row in b["rows"]:
            before = old.get(row["ticker"])
            if row["issues"] or not before:
                continue
            comparisons += 1
            status_changes += before["status"] != row["status"]
            if before["score"] is not None and row["score"] is not None:
                scores.append(abs(before["score"] - row["score"]))
    return {"version": VERSION, "research_only": True, "cohorts": reports,
            "comparable_security_periods": comparisons,
            "status_change_rate": status_changes / comparisons if comparisons else None,
            "mean_absolute_financial_score_change": sum(scores)/len(scores) if scores else None,
            "score_comparisons": len(scores)}


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("file", help="JSON cohort manifest with archived evidence and outcomes")
    args = parser.parse_args()
    with open(args.file, encoding="utf-8") as source:
        data = json.load(source)
        print(json.dumps(replay_series(data) if isinstance(data, list) else replay(data), indent=2, allow_nan=False))
