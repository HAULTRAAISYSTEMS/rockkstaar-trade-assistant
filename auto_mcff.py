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
# Thresholds by kind of business (industry_rubric.classify). Margins that fit a software company would fail a
# grocer or a steelmaker, and bank or REIT results are not measured by operating margin or free cash flow at all.
PROFILES = {
    "standard": dict(label="General operating company", avg_margin=.15, min_margin=.08, fcf_years=1.0, worst_drop=-.10,
                     growth=.05, growth_years=.70, latest_growth=True, margin_slip=.10),
    "retail": dict(label="Retail / consumer staples", avg_margin=.03, min_margin=.015, fcf_years=1.0, worst_drop=-.05,
                   growth=.03, growth_years=.70, latest_growth=True, margin_slip=.03),
    "cyclical": dict(label="Cyclical industrial / commodity", avg_margin=.08, min_margin=.0, fcf_years=.80, worst_drop=-.25,
                     growth=.03, growth_years=.50, latest_growth=False, margin_slip=.15),
    "utility": dict(label="Utility", avg_margin=.10, min_margin=.05, fcf_years=None, worst_drop=-.10,
                    growth=.02, growth_years=.70, latest_growth=False, margin_slip=.05),
    "financial": dict(label="Bank / insurer / lender", roe_avg=.10, roe_min=.05, equity_growth=True),
}
KIND_TO_PROFILE = {"standard": "standard", "software": "standard", "semis": "standard", "healthcare": "standard",
                   "payments": "standard", "retail": "retail", "cyclical": "cyclical", "utility": "utility",
                   "bank": "financial", "insurer": "financial", "capital_markets": "financial"}
# Kinds with no rule set yet are left undecided rather than judged by the wrong yardstick.
NO_RULES = {"reit": "REITs are judged on funds from operations, which are not in the cached history",
            "captive": "captive-finance industrials mix two business models",
            "biotech": "loss-making biotechs have no earnings history to test",
            "unsupported": "this is not an operating company"}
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
        out.append({"revenue": rev, "op_margin": op / rev, "fcf": cfo - abs(capex), "cfo": cfo,
                    "shares": _num(row.get("diluted_shares")), "end": row.get("period_end"),
                    "net_income": _num(row.get("net_income_num", row.get("net_income"))),
                    "equity": _num(row.get("equity", row.get("total_equity")))})
    return out[:7]


def fin_years(fund):
    """Annual rows for banks and insurers: net income and equity (newest first). Revenue need not exist."""
    out = []
    for row in (fund or {}).get("business_history") or []:
        ni = _num(row.get("net_income_num", row.get("net_income")))
        eq = _num(row.get("equity", row.get("total_equity")))
        if ni is None or not eq or eq <= 0:
            continue
        out.append({"net_income": ni, "equity": eq, "roe": ni / eq, "shares": _num(row.get("diluted_shares")),
                    "end": row.get("period_end")})
    return out[:7]


def _result(passed, score, reasons, tests=None):
    return {"passed": passed, "score": score, "reasons": reasons,
            "tests": tests if tests is not None else []}


def _grade(tests):
    ok = sum(1 for passed, _ in tests if passed)
    return _result(ok == len(tests), round(10 * ok / len(tests), 1),
                   [("pass: " if passed else "fail: ") + text for passed, text in tests],
                   [{"ok": bool(passed), "text": text} for passed, text in tests])


def _dilution(sh, n):
    if any(s is None or s <= 0 for s in sh):
        return None
    return (sh[0] / sh[-1]) ** (1 / n) - 1


def _moat(ys, p):
    margins = [y["op_margin"] for y in ys]
    avg = sum(margins) / len(margins)
    worst_drop = min((a["revenue"] / b["revenue"] - 1 for a, b in zip(ys, ys[1:])), default=0)
    tests = [(avg >= p["avg_margin"], f"average operating margin {avg:.1%} (needs {p['avg_margin']:.1%})"),
             (min(margins) >= p["min_margin"], f"lowest operating margin {min(margins):.1%} (needs {p['min_margin']:.1%})"),
             (worst_drop >= p["worst_drop"], f"worst revenue change {worst_drop:+.0%} (needs no drop worse than {-p['worst_drop']:.0%})")]
    if p["fcf_years"] is not None:
        share = sum(y["fcf"] > 0 for y in ys) / len(ys)
        tests.append((share >= p["fcf_years"], f"free cash flow positive in {share:.0%} of years (needs {p['fcf_years']:.0%})"))
    else:
        tests.append((all(y["cfo"] > 0 for y in ys), "operating cash flow positive every year (capital spending is expected)"))
    return _grade(tests)


def _ceo(ys, p):
    n = len(ys) - 1
    cagr = _dilution([y["shares"] for y in ys], n)
    if cagr is None:
        return _result(None, None, ["diluted share counts are missing for some years"])
    tests = [(cagr <= .02, f"share count change {cagr:+.1%} a year (needs 2% or less)")]
    if p["fcf_years"] is not None:
        tests.append((sum(y["fcf"] for y in ys) > 0, "free cash flow positive over the period"))
    else:
        tests.append((sum(y["cfo"] for y in ys) > 0, "operating cash flow positive over the period"))
    return _grade(tests)


def _future(ys, p):
    n = len(ys) - 1
    growth = [a["revenue"] / b["revenue"] - 1 for a, b in zip(ys, ys[1:])]
    cagr = (ys[0]["revenue"] / ys[-1]["revenue"]) ** (1 / n) - 1
    margins = [y["op_margin"] for y in ys]
    avg = sum(margins) / len(margins)
    share = sum(g > 0 for g in growth) / len(growth)
    tests = [(cagr >= p["growth"], f"revenue growth {cagr:+.1%} a year (needs {p['growth']:.0%})"),
             (share >= p["growth_years"], f"revenue grew in {share:.0%} of years (needs {p['growth_years']:.0%})"),
             (margins[0] >= avg - p["margin_slip"], f"latest operating margin {margins[0]:.1%} vs average {avg:.1%}")]
    if p["latest_growth"]:
        tests.insert(2, (growth[0] > 0, f"latest-year revenue change {growth[0]:+.0%}"))
    return _grade(tests)


def _financial(fund, p):
    """Banks and insurers: return on equity, equity growth, dilution. No operating margin or free cash flow."""
    ys = fin_years(fund)
    if len(ys) < MIN_YEARS:
        why = [f"only {len(ys)} fiscal years with net income and equity in the cached history; {MIN_YEARS} are needed"]
        return {k: _result(None, None, why) for k in ("moat", "ceo", "future")}
    roes = [y["roe"] for y in ys]
    avg = sum(roes) / len(roes)
    n = len(ys) - 1
    book_cagr = (ys[0]["equity"] / ys[-1]["equity"]) ** (1 / n) - 1
    moat = _grade([(avg >= p["roe_avg"], f"average return on equity {avg:.1%} (needs {p['roe_avg']:.0%})"),
                   (min(roes) >= p["roe_min"], f"lowest return on equity {min(roes):.1%} (needs {p['roe_min']:.0%})")])
    cagr = _dilution([y["shares"] for y in ys], n)
    ceo = (_result(None, None, ["diluted share counts are missing for some years"]) if cagr is None else
           _grade([(cagr <= .02, f"share count change {cagr:+.1%} a year (needs 2% or less)"),
                   (sum(y["net_income"] for y in ys) > 0, "net income positive over the period")]))
    future = _grade([(book_cagr >= .03, f"book equity growth {book_cagr:+.1%} a year (needs 3%)"),
                     (ys[0]["roe"] >= avg - .05, f"latest return on equity {ys[0]['roe']:.1%} vs average {avg:.1%}")])
    return {"moat": moat, "ceo": ceo, "future": future}


def kind_of(fund, ticker=None):
    try:
        import industry_rubric
        return industry_rubric.classify(fund, ticker)
    except Exception:
        return "standard"


def screen(fund, financials=None, ticker=None):
    """{gates, status, failed, undecided, rules, profile}.

    status is "all_pass", "concerns" (a rule failed) or "undecided" (not enough data or no rules for this kind of business).
    ``financials`` is the existing deterministic gate result ({"passed": bool|None, "score": ...}).
    """
    kind = kind_of(fund, ticker)
    name = KIND_TO_PROFILE.get(kind)
    gates = {}
    if name is None:
        why = [NO_RULES.get(kind, "no rule set exists for this kind of business yet")]
        gates.update({k: _result(None, None, why) for k in ("moat", "ceo", "future")})
        profile = {"kind": kind, "label": kind}
    elif name == "financial":
        gates.update(_financial(fund, PROFILES[name]))
        profile = {"kind": kind, "label": PROFILES[name]["label"], "rules": "financial"}
    else:
        p, ys = PROFILES[name], years(fund)
        if len(ys) >= MIN_YEARS:
            gates["moat"], gates["ceo"], gates["future"] = _moat(ys, p), _ceo(ys, p), _future(ys, p)
        else:
            why = [f"only {len(ys)} usable fiscal years of filed history; {MIN_YEARS} are needed"]
            gates.update({k: _result(None, None, why) for k in ("moat", "ceo", "future")})
        profile = {"kind": kind, "label": p["label"], "rules": name}
    f = financials or {}
    gates["financials"] = _result(f.get("passed") if isinstance(f.get("passed"), bool) else None,
                                  _num(f.get("score")), ["Fundamentals Engine scorecard from SEC filings"])
    gates = {k: gates[k] for k in ("moat", "ceo", "financials", "future")}
    failed = [LABELS[k] for k, g in gates.items() if g["passed"] is False]
    undecided = [LABELS[k] for k, g in gates.items() if g["passed"] is None]
    status = "concerns" if failed else "undecided" if undecided else "all_pass"
    return {"gates": gates, "status": status, "failed": failed, "undecided": undecided, "rules": RULES,
            "profile": profile,
            "note": "Automatic screen from reported numbers only, using rules for " + profile["label"].lower() +
                    ". It cannot judge moat quality, management character or disruption risk."}


# What the numbers cannot tell you. Shown beside each free rule so the walkthrough is honest about the part that is still yours to decide.
JUDGES = {
    "moat": "Why the margins are high: pricing power, switching costs, network effects, patents, scale. A margin rule cannot tell a lasting moat from a good few years.",
    "ceo": "Character and record: honesty with shareholders, insider ownership, acquisitions that paid off. Share count and cash flow are only a proxy for this.",
    "financials": "",
    "future": "Whether demand lasts 10 to 20 years and whether new technology or rivals could replace the product.",
}
ORDER = ("moat", "ceo", "financials", "future")


def walkthrough(scr, evaluation=None, drafts=None):
    """Step-by-step view of the free screen for the M.C.F.F. panel: per gate the rule, each test with the real number,
    the rule verdict, what the rule cannot judge, and where the investor's own call stands.

    Built from the same ``screen`` result the valuation and thesis pages read, so all of them agree. The rule verdict is
    provisional; only the investor's confirmed judgment (``evaluation``) counts toward a buy zone.
    """
    if not scr:
        return None
    ev_gates = (evaluation or {}).get("gates") or {}
    cards = []
    for key in ORDER:
        g = (scr.get("gates") or {}).get(key) or {}
        verdict = "undecided" if g.get("passed") is None else "rule_pass" if g["passed"] else "rule_fail"
        if key == "financials":
            yours = {"state": "automatic", "text": "Decided automatically from SEC filings. Nothing to confirm."}
        else:
            e = ev_gates.get(key) or {}
            draft = (drafts or {}).get(key) or {}
            if e.get("counted") and e.get("score") is not None:
                yours = {"state": "confirmed", "score": e.get("score"), "passed": e.get("passed"),
                         "text": "You confirmed this gate, so it counts."}
            elif draft.get("available"):
                yours = {"state": "draft", "score": draft.get("score"),
                         "text": "A free data draft is ready. Read it, then confirm or change it."}
            else:
                yours = {"state": "open", "text": "Not confirmed yet. It does not count toward a buy zone."}
        cards.append({"key": key, "label": LABELS[key], "rule": RULES.get(key, ""), "verdict": verdict,
                      "score": g.get("score"), "tests": g.get("tests") or [],
                      "reasons": g.get("reasons") or [], "judges": JUDGES.get(key, ""), "yours": yours})
    open_gates = [c["label"] for c in cards if c["yours"]["state"] in ("open", "draft")]
    feeds = ["Valuation and the thesis page read these same four verdicts."]
    if scr.get("status") == "all_pass" and open_gates:
        feeds.append("All four rules pass, so valuation labels quality Auto-screened until you confirm "
                     + ", ".join(open_gates) + ".")
    elif scr.get("status") == "concerns":
        feeds.append("Rule concerns on " + ", ".join(scr.get("failed") or []) + ". These are flags to look at, not a final no.")
    feeds.append("Buy zones need your confirmed Moat, CEO and Future. The free screen never unlocks a buy.")
    return {"status": scr.get("status"), "profile": scr.get("profile"), "cards": cards, "open": open_gates,
            "feeds": feeds, "note": scr.get("note")}
