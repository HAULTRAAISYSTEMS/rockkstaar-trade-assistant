"""Data drafts for the three judged M.C.F.F. gates: Moat, CEO, Future.

Moat, CEO and Future are the investor's judgment, and the gate stays closed
until they say so. What the app can do is start the work: score each gate
from numbers already in the company's filings, show every signal it used,
and let the investor confirm (or move the slider and confirm).

A draft is labelled DATA DRAFT, never counts toward a gate, and never
reaches "high" confidence: filings show the footprint of a moat or a good
CEO, not the thing itself.

Moat    gross margin level and stability, return on invested capital,
        operating margin.                      (pricing power and returns)
CEO     ROIC trend, share count (dilution vs buybacks), how consistently
        revenue grew, balance-sheet discipline, insider ownership.
                                               (capital allocation, execution)
Future  revenue growth rate, whether growth is holding up, operating margin
        trend, EPS growth.                     (demand and relevance)

Pure: takes the Fundamentals Engine scorecard.
"""
from __future__ import annotations

import statistics

GATES = ("moat", "ceo", "future")
MIN_SIGNALS = 2


def _f(v):
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    return None if x != x else x


def _rows(fund):
    return {r.get("key"): r for s in (fund or {}).get("sections") or [] for r in s.get("rows") or []}


def _series(fund, key):
    """Oldest → newest values of one history column."""
    hist = (fund or {}).get("history") or []
    vals = [(_f(h.get("year_offset")) or 0, _f(h.get(key))) for h in hist]
    vals = [v for _, v in sorted((o, v) for o, v in vals if v is not None)]
    return list(reversed(vals))   # history is newest-first by year_offset 0,1,2…


_MON = "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split()


def _period(fund, i=0):
    """Plain label for a history row: 'FY to Jan 2026' or 'last 12 mo'."""
    hist = (fund or {}).get("history") or []
    if i >= len(hist):
        return ""
    h = hist[i]
    if h.get("margins_are_ttm"):
        return "last 12 mo"
    end = str(h.get("period_end") or "")
    if len(end) >= 7 and end[5:7].isdigit():
        return f"FY to {_MON[int(end[5:7]) - 1]} {end[:4]}"
    return ""


def _oldest_period(fund):
    hist = (fund or {}).get("history") or []
    return _period(fund, len(hist) - 1) if hist else ""


def _pct(x):
    return f"{x * 100:.1f}%"


def _cagr(vals):
    if len(vals) < 2 or vals[0] <= 0 or vals[-1] <= 0:
        return None
    return (vals[-1] / vals[0]) ** (1 / (len(vals) - 1)) - 1


def _finish(gate, pts, signals, risks):
    if len(signals) < MIN_SIGNALS:
        return {"gate": gate, "available": False, "score": None, "signals": signals,
                "note": "Not enough filed data to draft this gate."}
    # Scale to the signals the filings could supply, so a missing data point
    # neither helps nor hurts the draft.
    possible = sum(x["max"] for x in signals)
    # Capped at 9: filings show the footprint of a moat or a good CEO, not proof.
    score = max(0.0, min(9.0, round(pts / possible * 10 * 2) / 2)) if possible else 0.0
    return {"gate": gate, "available": True, "origin": "data_draft", "score": score,
            "confidence": "medium" if len(signals) >= 4 else "low",
            "signals": signals, "risks": risks,
            "evidence": "\n".join(f"• {s['text']}" for s in signals),
            "risk_text": "\n".join(f"• {r}" for r in risks)}


def _btype(fund):
    return (fund or {}).get("business_type") or "standard"


def _roe(fund):
    """ROE as a fraction (the scorecard reports percent)."""
    roe = _f((fund or {}).get("roe"))
    if roe is not None and abs(roe) > 1.5:
        roe = roe / 100
    return roe


def _returns_signal(fund, pts, sig, risks):
    """Banks, insurers and lenders are judged on return on equity: their
    ROIC counts customer deposits or loan funding as invested capital."""
    roe = _roe(fund)
    bt = _btype(fund)
    if roe is None:
        return pts
    bar = (0.15, 0.12, 0.10) if bt in ("bank", "insurer") else (0.20, 0.15, 0.10)
    p = 3 if roe >= bar[0] else 2 if roe >= bar[1] else 1 if roe >= bar[2] else 0
    who = {"bank": "banks", "insurer": "insurers", "captive": "a maker with a lending arm"}.get(bt, "this business")
    sig.append({"text": f"Return on equity {_pct(roe)} — the measure used for {who}", "pts": p, "max": 3})
    if p == 0:
        risks.append(f"ROE {_pct(roe)} is below what a strong {'bank' if bt == 'bank' else 'insurer' if bt == 'insurer' else 'company'} earns.")
    return pts + p


def moat(fund):
    pts, sig, risks = 0.0, [], []
    gm = _series(fund, "gross_margin_num") if _btype(fund) not in ("bank", "insurer") else []
    if gm:
        g = gm[-1]
        p = 3 if g >= 0.60 else 2 if g >= 0.40 else 1 if g >= 0.25 else 0
        pts += p
        sig.append({"text": f"Gross margin {_pct(g)} ({_period(fund)}) — {'strong' if p == 3 else 'healthy' if p == 2 else 'thin'} pricing power", "pts": p, "max": 3})
        if p == 0:
            risks.append(f"Gross margin {_pct(g)} leaves little room to absorb competition.")
    if len(gm) >= 3:
        sd = statistics.pstdev(gm)
        p = 2 if sd <= 0.03 else 1 if sd <= 0.06 else 0
        pts += p
        sig.append({"text": f"Gross margin {'steady' if p == 2 else 'fairly steady' if p == 1 else 'swings'} across {len(gm)} years (±{sd * 100:.1f} pts)", "pts": p, "max": 2})
        if p == 0:
            lo = min(gm)
            idx = len(gm) - 1 - gm.index(lo)          # history index of the weakest year
            risks.append(f"Gross margin swung from {_pct(lo)} ({_period(fund, idx)}) to {_pct(max(gm))}. "
                         "Check whether the dip was a one-time charge (write-down, export ban) before reading it as weak pricing power.")
    om = _series(fund, "operating_margin_num")
    gaap_loss = bool(om) and om[-1] < 0
    if _btype(fund) in ("bank", "insurer", "captive"):
        pts = _returns_signal(fund, pts, sig, risks)
        roic = rs = None
    else:
        roic = _f((fund or {}).get("roic"))
    if roic is not None and abs(roic) > 1.5:      # the scorecard reports ROIC in percent
        roic = roic / 100
    label = "same figure as the Financials card"
    if _btype(fund) not in ("bank", "insurer", "captive"):
        rs = _series(fund, "roic_num")
    if roic is not None and gaap_loss and roic > 0.08 and rs:
        # A provider ROIC far above zero while the company loses money on a
        # GAAP basis is an adjusted (non-GAAP) figure; it would flatter the moat.
        risks.append(f"The provider's ROIC ({_pct(roic)}) is an adjusted figure that contradicts the GAAP "
                     f"operating loss; the year-end GAAP ROIC ({_pct(rs[-1])}) is used instead.")
        roic, label = rs[-1], "year-end, GAAP"
    if roic is None and _btype(fund) not in ("bank", "insurer", "captive"):
        roic = rs[-1] if rs else None
        label = "year-end"
    if roic is not None:
        p = 3 if roic >= 0.20 else 2 if roic >= 0.12 else 1 if roic >= 0.08 else 0
        pts += p
        sig.append({"text": f"Return on invested capital {_pct(roic)} ({label})", "pts": p, "max": 3})
        if p == 0:
            risks.append(f"ROIC {_pct(roic)} is near or below the cost of capital.")
    if gaap_loss:
        risks.append(f"Operating margin is {_pct(om[-1])} on a GAAP basis — the advantage is not yet showing up as profit.")
    if om:
        p = 2 if om[-1] >= 0.25 else 1 if om[-1] >= 0.15 else 0
        pts += p
        sig.append({"text": f"Operating margin {_pct(om[-1])} ({_period(fund)})", "pts": p, "max": 2})
    out = _finish("moat", pts, sig, risks)
    if out.get("available") and gaap_loss and out["score"] > 6.5:
        out["score"] = 6.5      # an unprofitable business has not proven its moat yet
        out["capped"] = "Capped at 6.5 while the company loses money on a GAAP basis."
    return out


def ceo(fund):
    pts, sig, risks = 0.0, [], []
    rows = _rows(fund)
    # A lender's ROIC moves with its loan book, not with management's choices.
    rs = _series(fund, "roic_num") if _btype(fund) == "standard" or _btype(fund) == "payments" else []
    if len(rs) >= 2:
        d = rs[-1] - rs[0]
        p = 2 if d >= 0.02 else 1 if d >= -0.02 else 0
        word = 'rising' if p == 2 else 'holding' if p == 1 else 'falling'
        if rs[-1] < 0 and p == 2:
            p, word = 1, "improving but still negative"
        pts += p
        sig.append({"text": f"Year-end ROIC {_pct(rs[0])} ({_oldest_period(fund)}) → {_pct(rs[-1])} ({_period(fund)}), {word}", "pts": p, "max": 2})
        if p == 0:
            risks.append("Returns on capital are falling — check where new money is going.")
    dil = rows.get("share_dilution") or {}
    if dil.get("passed") is not None:
        # Weighted 3: stock pay that grows the share count every year is the
        # clearest capital-allocation signal a filing shows.
        p = 3 if dil["passed"] else 0
        pts += p
        sig.append({"text": f"Share count: {dil.get('value') or ('not diluting' if dil['passed'] else 'diluting')}", "pts": p, "max": 3})
        if not dil["passed"]:
            risks.append(f"Shareholders are being diluted ({dil.get('value') or 'share count rising'}) — check how much of pay is in stock.")
    rev = _series(fund, "revenue_num")
    if len(rev) >= 3:
        ups = sum(1 for a, b in zip(rev, rev[1:]) if b > a)
        n = len(rev) - 1
        p = 3 if ups == n else 2 if ups >= n - 1 else 0
        pts += p
        sig.append({"text": f"Revenue grew in {ups} of {n} years", "pts": p, "max": 3})
    bv = rows.get("book_value_growth") or {}
    if bv.get("passed") is not None:
        p = 2 if bv["passed"] is True else 1 if bv["passed"] == "partial" else 0
        pts += p
        sig.append({"text": f"Book value: {bv.get('value')}", "pts": p, "max": 2})
    for key, label in (("debt_to_equity", "Debt-to-equity"), ("cash_covers_debt", "Cash vs debt")):
        r = rows.get(key) or {}
        if r.get("passed") is not None:
            p = 1 if r["passed"] else 0
            pts += p
            sig.append({"text": f"{label}: {r.get('value')}", "pts": p, "max": 1})
    ins = _f((fund or {}).get("insider_pct"))
    if ins is not None:
        ins = ins / 100 if ins > 1 else ins
        p = 1 if ins >= 0.05 else 0
        pts += p
        sig.append({"text": f"Insiders own {_pct(ins)}", "pts": p, "max": 1})
    return _finish("ceo", pts, sig, risks)


def future(fund):
    pts, sig, risks = 0.0, [], []
    rows = _rows(fund)
    rev = _series(fund, "revenue_num")
    g = _cagr(rev)
    if g is not None:
        p = 4 if g >= 0.20 else 3 if g >= 0.10 else 2 if g >= 0.05 else 1 if g > 0 else 0
        pts += p
        sig.append({"text": f"Revenue compounding {_pct(g)}/yr over {len(rev) - 1} years", "pts": p, "max": 4})
        if g <= 0:
            risks.append("Revenue is not growing — demand may be fading.")
        if len(rev) >= 2 and rev[-2] > 0:
            last = rev[-1] / rev[-2] - 1
            p = 2 if last >= g else 1 if last > 0 else 0
            pts += p
            sig.append({"text": f"Latest year {_pct(last)}, {_period(fund)} ({'holding or accelerating' if p == 2 else 'slowing' if p == 1 else 'shrinking'})", "pts": p, "max": 2})
            if p < 2:
                risks.append(f"Growth slowed to {_pct(last)} last year.")
    om = _series(fund, "operating_margin_num")
    if len(om) >= 2:
        d = om[-1] - om[0]
        p = 2 if d >= 0.02 else 1 if d >= -0.02 else 0
        pts += p
        sig.append({"text": f"Operating margin {_pct(om[0])} ({_oldest_period(fund)}) → {_pct(om[-1])} ({_period(fund)})", "pts": p, "max": 2})
    eps = rows.get("eps_growth") or {}
    if eps.get("passed") is not None:
        p = 2 if eps["passed"] is True else 0
        pts += p
        sig.append({"text": f"EPS growth: {eps.get('value')}", "pts": p, "max": 2})
    out = _finish("future", pts, sig, risks)
    if out.get("available"):
        out["risk_text"] = (out["risk_text"] + "\n" if out["risk_text"] else "") + \
            "• Filings show past demand only — check disruption risk and the 10–20 year market yourself."
    return out


def drafts(fund) -> dict:
    if not fund or fund.get("error") or not (fund.get("history") or fund.get("sections")):
        return {g: {"gate": g, "available": False, "score": None, "signals": [],
                    "note": "No filed financials to draft from."} for g in GATES}
    return {"moat": moat(fund), "ceo": ceo(fund), "future": future(fund)}
