"""Earnings valuation journal — every model revision, explained.

The institutional model is saved once per financial revision (a new 10-Q /
10-K or a reconciled earnings release), so the saved points are already a
journal. This turns consecutive points into entries that answer, in plain
English:

  * what the quarter showed against the prior quarter and the prior year
    (revenue, margins, cash flow) — from the filed quarters;
  * how the results compared with what the previous model had assumed
    (growth delivered vs assumed, operating margin vs the model's target);
  * dilution (diluted shares before → after);
  * management guidance against what was later reported;
  * whether intrinsic value rose, fell or held, and how much of the move came
    from new filed results versus changed assumptions (the model's own bridge:
    the new inputs run through the old assumptions).

Nothing is recalculated here: values come from the saved, dated models. A
revision that crosses a stock split or a model change is shown, not bridged.
"""
from __future__ import annotations

from datetime import date


def _num(x):
    return float(x) if isinstance(x, (int, float)) and not isinstance(x, bool) and x == x else None


def _day(x):
    try:
        return date.fromisoformat(str(x)[:10])
    except (TypeError, ValueError):
        return None


def _money(v):
    if v is None:
        return "—"
    a, s = abs(v), "-" if v < 0 else ""
    if a >= 1e9:
        return f"{s}${a / 1e9:,.2f}B"
    if a >= 1e6:
        return f"{s}${a / 1e6:,.0f}M"
    return f"{s}${a:,.2f}"


def _pct(v, signed=False, d=1):
    if v is None:
        return "—"
    return f"{v * 100:+.{d}f}%" if signed else f"{v * 100:.{d}f}%"


def delivered_vs_assumed(before, after):
    """Annualised revenue growth delivered between two models vs the growth the
    earlier model assumed; operating margin delivered vs the earlier model's."""
    bi, ai = (before or {}).get("inputs") or {}, (after or {}).get("inputs") or {}
    b0, b1 = _day(before.get("period_end")), _day(after.get("period_end"))
    rev0, rev1 = _num(bi.get("revenue")), _num(ai.get("revenue"))
    assumed = _num(((before.get("assumptions") or {}).get("base") or {}).get("growth"))
    out = []
    if rev0 and rev1 and rev0 > 0 and b0 and b1 and b1 > b0:
        years = (b1 - b0).days / 365.25
        if years >= 0.2:
            got = (rev1 / rev0) ** (1 / years) - 1
            row = {"metric": "Revenue growth (annualised)", "assumed": assumed, "delivered": got,
                   "assumed_fmt": _pct(assumed), "delivered_fmt": _pct(got)}
            if assumed is not None:
                row["verdict"] = ("ahead of" if got > assumed + 0.02 else "behind" if got < assumed - 0.02 else "in line with")
            out.append(row)
    m0 = _num(bi.get("operating_margin"))
    m1 = _num(ai.get("operating_margin"))
    target = _num(((before.get("assumptions") or {}).get("base") or {}).get("margin"))
    if m1 is not None and (m0 is not None or target is not None):
        ref = target if target is not None else m0
        out.append({"metric": "Operating margin", "assumed": ref, "delivered": m1,
                    "assumed_fmt": _pct(ref) + (" (model target)" if target is not None else " (prior)"),
                    "delivered_fmt": _pct(m1),
                    "verdict": "ahead of" if m1 > ref + 0.01 else "behind" if m1 < ref - 0.01 else "in line with"})
    return out


def dilution(before, after):
    s0 = _num(((before or {}).get("inputs") or {}).get("shares"))
    s1 = _num(((after or {}).get("inputs") or {}).get("shares"))
    if not s0 or not s1:
        return None
    return {"before": s0, "after": s1, "change": s1 / s0 - 1}


FIELD_LABELS = {"revenue": "Revenue (trailing)", "initial_margin": "Starting cash margin", "fcf": "Free cash flow",
                "sbc": "Stock-based pay", "cash": "Cash", "debt": "Debt", "shares": "Diluted shares",
                "earnings": "Earnings", "equity": "Book equity", "dividends": "Dividends",
                "bridge_investments": "Investments in the equity bridge", "finance_lease_debt": "Finance leases",
                "minority_claims": "Minority interests"}


def _fmt_field(k, v):
    if v is None:
        return "—"
    if k == "initial_margin":
        return _pct(v)
    if k == "shares":
        return f"{v / 1e6:,.0f}M"
    return _money(v)


def explain(ch, dv, delivered):
    if not ch:
        return "This revision can't be bridged to the previous model (a stock split or a model change)."
    parts = [f"Intrinsic value {ch['direction']} from {_money(ch['previous'])} to {_money(ch['current'])} a share"]
    if ch.get("input_effect") is not None and ch.get("assumption_effect") is not None:
        parts.append(f"{_money(ch['input_effect'])} from new filed results and "
                     f"{_money(ch['assumption_effect'])} from changed assumptions")
    for d in delivered:
        if d.get("verdict"):
            parts.append(f"{d['metric'].lower()} {d['delivered_fmt']} was {d['verdict']} the {d['assumed_fmt']} assumed")
    if dv and abs(dv["change"]) >= 0.005:
        parts.append(f"diluted shares {_pct(dv['change'], signed=True)}")
    if ch["direction"] == "unchanged":
        parts.append("the results confirmed the existing assumptions")
    return "; ".join(parts) + "."


def build(points, quarters=None, releases=None, comparison=None, guidance=None):
    """Journal entries newest first, plus the latest quarter comparison."""
    import intrinsic_research as research
    done = [p for p in points or [] if ((p.get("values") or {}).get("base")) is not None]
    entries = []
    for before, after in zip(done, done[1:]):
        if before.get("period_end") == after.get("period_end") and before.get("version") == after.get("version"):
            continue           # same filing re-priced, not an earnings revision
        ch = research.change(before, after)
        delivered = delivered_vs_assumed(before, after)
        dv = dilution(before, after)
        inputs = [{"label": FIELD_LABELS.get(c["field"], c["field"]), "before": _fmt_field(c["field"], c["before"]),
                   "after": _fmt_field(c["field"], c["after"])} for c in (ch or {}).get("inputs_changed") or []]
        entries.append({"period_end": after.get("period_end"), "previous_period_end": before.get("period_end"),
                        "recorded": str(after.get("created_at") or "")[:10],
                        "previous": (ch or {}).get("previous"), "current": (ch or {}).get("current"),
                        "previous_fmt": _money((ch or {}).get("previous")), "current_fmt": _money((ch or {}).get("current")),
                        "direction": (ch or {}).get("direction") or "not comparable",
                        "input_effect_fmt": _money((ch or {}).get("input_effect")),
                        "assumption_effect_fmt": _money((ch or {}).get("assumption_effect")),
                        "inputs": inputs[:8], "assumptions": (ch or {}).get("assumptions_changed") or [],
                        "delivered": delivered, "dilution": dv, "text": explain(ch, dv, delivered),
                        "version": after.get("version")})
    entries.reverse()
    first = done[0] if done else None
    return {"available": bool(done), "entries": entries,
            "first": ({"period_end": first.get("period_end"), "value_fmt": _money(first["values"]["base"]),
                       "recorded": str(first.get("created_at") or "")[:10]} if first else None),
            "comparison": comparison, "guidance": (guidance or [])[-6:],
            "note": "Every saved model is kept. A new filing or reconciled earnings release triggers a "
                    "recalculation; the value moves only when the filed results or the assumptions change."}
