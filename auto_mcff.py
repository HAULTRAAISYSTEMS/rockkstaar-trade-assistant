"""Automatic, provisional M.C.F.F. screen from reported numbers only. No AI.

It reads the multi-year annual history already cached from SEC filings and tests
plain, public rules. It cannot judge the quality of a moat, a manager's character
or disruption risk, so a pass here is only ever *provisional*: fair value and the
direction of the price can appear without any AI run, but the strongest zones and
every buy permission still need the investor's own confirmed M.C.F.F.

Fail closed: fewer than five usable fiscal years, or a missing input, leaves a
gate undecided (None), never passed.
"""
from __future__ import annotations

MIN_YEARS = 5
RULES = {
    "moat": "Average operating margin at least 15%, never below 8%, free cash flow positive every year, and no revenue drop worse than 10%.",
    "ceo": "Diluted share count grew no faster than 2% a year, and free cash flow summed over the period is positive. This is a capital-allocation proxy only; it does not judge the person.",
    "financials": "The Fundamentals Engine gate, calculated from SEC filings.",
    "future": "Revenue grew at least 5% a year on average, grew in at least 70% of years, grew in the latest year, and the operating margin is not more than 10 points below its average.",
}
LABELS = {"moat": "Moat", "ceo": "CEO", "financials": "Financials", "future": "Future"}


def _num(v):
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) and v == v else None


def years(fund):
    """Usable annual rows, newest first; each needs revenue, operating income and cash flow."""
    out = []
    for row in (fund or {}).get("business_history") or []:
        rev, op = _num(row.get("revenue")), _num(row.get("operating_income"))
        cfo, capex = _num(row.get("cfo")), _num(row.get("capex"))
        if not rev or rev <= 0 or op is None or cfo is None or capex is None:
            continue
        out.append({"revenue": rev, "op_margin": op / rev, "fcf": cfo - abs(capex),
                    "shares": _num(row.get("diluted_shares")), "end": row.get("period_end")})
    return out[:7]


def _result(passed, score, reasons):
    return {"passed": passed, "score": score, "reasons": reasons}


def _moat(ys):
    margins = [y["op_margin"] for y in ys]
    avg = sum(margins) / len(margins)
    worst_drop = min((a["revenue"] / b["revenue"] - 1 for a, b in zip(ys, ys[1:])), default=0)
    tests = [(avg >= .15, f"average operating margin {avg:.0%} (needs 15%)"),
             (min(margins) >= .08, f"lowest operating margin {min(margins):.0%} (needs 8%)"),
             (all(y["fcf"] > 0 for y in ys), "free cash flow positive every year"),
             (worst_drop >= -.10, f"worst revenue change {worst_drop:+.0%} (needs no drop worse than 10%)")]
    return _grade(tests)


def _ceo(ys):
    sh = [y["shares"] for y in ys]
    if any(s is None or s <= 0 for s in sh):
        return _result(None, None, ["diluted share counts are missing for some years"])
    n = len(ys) - 1
    cagr = (sh[0] / sh[-1]) ** (1 / n) - 1
    total = sum(y["fcf"] for y in ys)
    return _grade([(cagr <= .02, f"share count change {cagr:+.1%} a year (needs 2% or less)"),
                   (total > 0, "free cash flow positive over the period")])


def _future(ys):
    n = len(ys) - 1
    growth = [a["revenue"] / b["revenue"] - 1 for a, b in zip(ys, ys[1:])]
    cagr = (ys[0]["revenue"] / ys[-1]["revenue"]) ** (1 / n) - 1
    margins = [y["op_margin"] for y in ys]
    avg = sum(margins) / len(margins)
    return _grade([(cagr >= .05, f"revenue growth {cagr:+.1%} a year (needs 5%)"),
                   (sum(g > 0 for g in growth) / len(growth) >= .70, "revenue grew in at least 70% of years"),
                   (growth[0] > 0, f"latest-year revenue change {growth[0]:+.0%}"),
                   (margins[0] >= avg - .10, f"latest operating margin {margins[0]:.0%} vs average {avg:.0%}")])


def _grade(tests):
    ok = sum(1 for passed, _ in tests if passed)
    return _result(ok == len(tests), round(10 * ok / len(tests), 1),
                   [("pass: " if passed else "fail: ") + text for passed, text in tests])


def screen(fund, financials=None):
    """{gates: {key: {passed, score, reasons}}, status, failed, rules}.

    status is "all_pass", "concerns" (a rule failed) or "undecided" (not enough data).
    ``financials`` is the existing deterministic gate result ({"passed": bool|None, "score": ...}).
    """
    ys = years(fund)
    gates = {}
    if len(ys) >= MIN_YEARS:
        gates["moat"], gates["ceo"], gates["future"] = _moat(ys), _ceo(ys), _future(ys)
    else:
        why = [f"only {len(ys)} usable fiscal years of filed history; {MIN_YEARS} are needed"]
        gates.update({k: _result(None, None, why) for k in ("moat", "ceo", "future")})
    f = financials or {}
    gates["financials"] = _result(f.get("passed") if isinstance(f.get("passed"), bool) else None,
                                  _num(f.get("score")), ["Fundamentals Engine scorecard from SEC filings"])
    gates = {k: gates[k] for k in ("moat", "ceo", "financials", "future")}
    failed = [LABELS[k] for k, g in gates.items() if g["passed"] is False]
    undecided = [LABELS[k] for k, g in gates.items() if g["passed"] is None]
    status = "concerns" if failed else "undecided" if undecided else "all_pass"
    return {"gates": gates, "status": status, "failed": failed, "undecided": undecided, "rules": RULES,
            "note": "Automatic screen from reported numbers only. It cannot judge moat quality, management character or disruption risk."}
