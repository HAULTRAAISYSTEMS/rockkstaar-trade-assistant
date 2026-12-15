"""M.C.F.F. investment engine: Moat → CEO → Financials → Future.

Four gates, evaluated in that order. Each carries a score out of 10, the
evidence behind it, sources, risks, a confidence level and the date it was
last checked, and says where it came from:

- Financials is VERIFIED: scored from the Fundamentals Engine scorecard,
  which reads the company's SEC filings (TTM figures from Finnhub where
  noted). The score is the scorecard's own percentage on a 10-point scale.
- Moat, CEO and Future are judgments. The investor scores them. A drafted
  write-up (from the AI) is labeled INTERPRETATION and does not count toward
  a gate until the investor saves it as their own.

Status
------
BUY ZONE    every gate passes AND the price is at or below the investor's buy
            zone top (or, with no zone set, the app's value zone reads Load or
            Accumulate)
HOLD        every gate passes but the price is above the buy zone, or the
            price is unknown: own it, do not add
DO NOT BUY  any gate fails, or the research is not complete

A lower price alone never produces BUY ZONE: the gates come first.
"""
from __future__ import annotations

from datetime import date

GATES = ("moat", "ceo", "financials", "future")
GATE_LABELS = {"moat": "Moat", "ceo": "CEO", "financials": "Financials", "future": "Future"}
GATE_PROMPTS = {
    "moat": "Competitive advantage: pricing power, switching costs, network effects, intellectual property, scale.",
    "ceo": "Leadership: execution record, insider ownership, capital allocation, alignment with shareholders.",
    "financials": "Revenue and earnings growth, free cash flow, margins, debt, valuation.",
    "future": "Long-term demand for what it sells, technological relevance, disruption risk, 10–20 year outlook.",
}
DEFAULT_PASS = {"moat": 7.0, "ceo": 6.0, "financials": 6.0, "future": 7.0}
CONFIDENCE = ("low", "medium", "high")
INSUFFICIENT = "INSUFFICIENT EVIDENCE"      # nothing failed, but not enough is known to buy
GOOD_ZONES = ("load", "accumulate")


def _f(v):
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    return None if x != x else x


# ── Financials: verified ─────────────────────────────────────────────────

def financials_gate(fund: dict | None, *, fetched_at: str | None = None, threshold: float | None = None) -> dict:
    """Preserve existing Fundamentals score; fail closed when provenance is insufficient."""
    threshold = threshold if threshold is not None else DEFAULT_PASS["financials"]
    base = {"gate": "financials", "origin": "verified", "threshold": threshold}
    if not fund or fund.get("error") or fund.get("score_percent") is None:
        return {**base, "score": None, "passed": None, "confidence": None,
                "evidence": [], "risks": [], "sources": [],
                "note": (fund or {}).get("verdict_reason") or "No scored Fundamentals Engine evidence."}
    pct = _f(fund.get("score_percent"))
    scored = _f(fund.get("scored_metrics"))
    total = _f(fund.get("total_metrics"))
    if pct is None or not 0 <= pct <= 100 or scored is None or total is None or total <= 0 or scored <= 0 or scored > total:
        return {**base, "score": None, "passed": None, "confidence": "low",
                "evidence": [], "risks": [], "sources": [],
                "note": "Invalid or incomplete metric coverage; financial gate not scored."}
    coverage = scored / total
    evidence = []
    for sec in fund.get("sections") or []:
        for row in sec.get("rows") or []:
            if row.get("passed") is None:
                continue
            evidence.append({"section": sec.get("name"), "label": row.get("label"), "value": row.get("value"),
                             "passed": bool(row.get("passed"))})
    if not evidence:
        return {**base, "score": None, "passed": None, "confidence": "low",
                "evidence": [], "risks": [], "sources": [],
                "note": "No individually verified financial metrics; score withheld."}
    raw_flags = fund.get("red_flags") or []
    # Only a live filed disclosure (restatement, bankruptcy, delisting notice, late
    # filing) or earnings not backed by cash fails the gate outright. Balance-sheet
    # warnings (current ratio, goodwill share, debt growth) already lower the
    # Fundamentals Engine score and its Report Card verdict; failing the gate on
    # them as well counted the same weakness twice and disagreed with the card.
    def _text(f):
        return f if isinstance(f, str) else (f.get("text") or f.get("label") or str(f))
    resolved = list(fund.get("resolved_events") or [])
    later = _latest_period(fund)
    kept = []
    for f in raw_flags:
        if _caught_up(f, later):
            resolved.append(f"{_text(f)} Resolved — the company has filed results for a later period "
                            f"(through {later.isoformat()}).")
        else:
            kept.append(f)
    raw_flags = kept
    hard = [f for f in raw_flags if isinstance(f, str) or f.get("key") in GATE_FAIL_FLAGS]
    flags = [_text(f) for f in hard]
    warnings = [_text(f) for f in raw_flags if f not in hard]
    score = round(pct / 10, 1)
    confidence = "high" if coverage >= 0.85 else "medium" if coverage >= 0.6 else "low"
    # Low coverage may describe a partial company filing; it cannot pass the investment gate.
    passed = (score >= threshold and not flags) if coverage >= 0.6 else None
    ends = fund.get("fiscal_period_ends") or []
    sources = [{"label": "Fundamentals Engine (SEC filing data where available)" +
                (f" · fiscal period ended {ends[0]}" if ends else ""),
                "url": f"/research?ticker={fund.get('ticker') or ''}"}]
    for note in fund.get("source_notes") or []:
        sources.append({"label": str(note), "url": None})
    return {**base, "score": score, "passed": passed, "confidence": confidence,
            "evidence": evidence, "blocking_flags": flags, "risks": flags + warnings, "warnings": warnings,
            "resolved_events": resolved, "sources": sources[:6],
            "verdict": fund.get("verdict"), "coverage": f"{int(scored)} of {int(total)} metrics scored",
            "verified_on": (fetched_at or "")[:10] or None,
            "business_type": fund.get("business_type") or "standard",
            "note": " ".join(x for x in (
                fund.get("business_note"),
                ("Financial evidence coverage is below 60%; gate cannot pass." if coverage < 0.6
                 else "A live filed red flag fails this gate regardless of score." if flags else
                 "Warnings lower the score but do not fail the gate on their own." if warnings else None)) if x) or None}

CATCH_UP_FLAGS = {"late_filing", "delisting_notice", "auditor_changed"}


def _latest_period(fund):
    from datetime import datetime as _dt
    ends = list(fund.get("fiscal_period_ends") or []) + [r.get("period_end") for r in fund.get("history") or []]
    best = None
    for e in ends:
        try:
            d = _dt.strptime(str(e)[:10], "%Y-%m-%d").date()
        except (TypeError, ValueError):
            continue
        best = d if best is None or d > best else best
    return best


def _caught_up(flag, later):
    """A late-filing, listing-standard or auditor-change notice is history once
    the company has filed results for a period ending well after the notice
    (works even on a scorecard cached before filing signals carried 'resolved')."""
    import re as _re
    from datetime import datetime as _dt, timedelta as _td
    if isinstance(flag, str) or flag.get("key") not in CATCH_UP_FLAGS or not later:
        return False
    m = _re.search(r"Filed (\d{4}-\d{2}-\d{2})", flag.get("label") or "")
    if not m:
        return False
    filed = _dt.strptime(m.group(1), "%Y-%m-%d").date()
    return later > filed + _td(days=180)


GATE_FAIL_FLAGS = {"restated_financials", "bankruptcy_filing", "delisting_notice", "late_filing",
                   "income_positive_fcf_negative"}


def history_growth(fund: dict | None) -> dict:
    """Compound annual growth of revenue, net income and free cash flow over
    the years the filings cover (newest row first in the history table)."""
    rows = (fund or {}).get("history") or []
    out = {}
    for key, name in (("revenue_num", "revenue"), ("net_income_num", "net_income"), ("fcf_num", "fcf")):
        vals = [(r.get("year_offset"), _f(r.get(key))) for r in rows if _f(r.get(key)) is not None]
        if len(vals) < 2:
            continue
        (y0, new), (y1, old) = vals[0], vals[-1]
        years = (y1 or 0) - (y0 or 0)
        if years <= 0 or old is None or new is None or old <= 0 or new <= 0:
            out[name] = {"cagr": None, "years": years, "note": "not meaningful (a loss year or no base)"}
            continue
        out[name] = {"cagr": (new / old) ** (1 / years) - 1, "years": years}
    return out


# ── Valuation and scenarios ──────────────────────────────────────────────

FADE_YEARS = 10                     # growth slows to its long-run rate over ~10 years
LONG_RUN = {"conservative": 0.04, "base": 0.06, "optimistic": 0.08}   # mature-company EPS growth
CASE_START = {"conservative": 0.7, "base": 1.0, "optimistic": 1.2}     # × today's pace
CASE_PE = {"conservative": 0.85, "base": 1.0, "optimistic": 1.1}


def latest_growth(fund: dict | None) -> dict:
    """Last year's growth of revenue and net income (newest two filed years)."""
    rows = sorted((fund or {}).get("history") or [], key=lambda r: _f(r.get("year_offset")) or 0)
    out = {}
    for key, name in (("revenue_num", "revenue"), ("net_income_num", "net_income")):
        vals = [_f(r.get(key)) for r in rows if _f(r.get(key)) is not None]
        if len(vals) >= 2 and vals[1] and vals[1] > 0 and vals[0] > 0:
            out[name] = vals[0] / vals[1] - 1
    return out


def current_pace(fund: dict | None) -> float | None:
    """Where the company is now: last year counts 60%, the multi-year trend
    40%, taking the weaker of revenue and earnings so one good line can't
    carry it. Clamped to -10%..45%."""
    hist, last = history_growth(fund), latest_growth(fund)
    paces = []
    for k in ("revenue", "net_income"):
        cagr = (hist.get(k) or {}).get("cagr")
        lt = last.get(k)
        if cagr is not None and lt is not None:
            paces.append(0.6 * lt + 0.4 * cagr)
        elif cagr is not None or lt is not None:
            paces.append(cagr if cagr is not None else lt)
    if not paces:
        return None
    return max(-0.10, min(0.45, min(paces)))


def faded(g0: float, g_long: float, years: int) -> tuple[float, float]:
    """Average yearly growth over `years` when growth slides in a straight
    line from g0 to g_long over FADE_YEARS, and the growth left at the end."""
    prod = 1.0
    for t in range(1, years + 1):
        prod *= 1 + g0 + (g_long - g0) * min(t / FADE_YEARS, 1.0)
    return prod ** (1 / years) - 1, g0 + (g_long - g0) * min(years / FADE_YEARS, 1.0)


def mature_pe(growth_left: float) -> float:
    """What the market usually pays for that much growth: about 14 + 1.5×
    the growth rate in percent (6% → 23×, 10% → 29×), between 12× and 35×."""
    return max(12.0, min(35.0, 14 + 150 * growth_left))


def assumptions_for(pace: float | None, pe: float | None, years: int) -> dict:
    """Starting points for one horizon. Short horizons stay close to today's
    pace and P/E; long ones fade toward a mature company's growth and P/E.
    Never assumes the market pays more than today's multiple (optimistic +10%)."""
    growth, exit_pe = {}, {}
    for c in ("conservative", "base", "optimistic"):
        if pace is None:
            growth[c] = None
            g_end = LONG_RUN[c]
        else:
            # A shrinking company: the bad case shrinks faster, the good case recovers.
            g0 = min(0.50, pace * CASE_START[c]) if pace > 0 else pace * {"conservative": 1.3, "base": 1.0, "optimistic": 0.5}[c]
            g_long = min(LONG_RUN[c], max(g0, 0.0) + 0.03)      # a slow grower doesn't speed up
            avg, g_end = faded(g0, g_long, years)
            growth[c] = round(avg, 4)
        if pe and pe > 0:
            w = min(years / FADE_YEARS, 1.0)
            blend = pe * (1 - w) + mature_pe(g_end) * w
            exit_pe[c] = round(min(blend * CASE_PE[c], pe * CASE_PE[c]), 1)
        else:
            exit_pe[c] = None
    return {"growth": growth, "exit_pe": exit_pe}


def default_assumptions(fund: dict | None, pe: float | None) -> dict:
    """Starting points the investor is expected to edit, from where the
    company is now (its own filings — the app has no analyst forecasts) and
    the horizon. One set per horizon (by_years) so switching 5y → 10y
    changes them."""
    pe = _f(pe)
    pace = current_pace(fund)
    by_years = {n: assumptions_for(pace, pe, n) for n in range(1, 21)}
    return {
        "years": 5, **by_years[5], "by_years": by_years,
        "pace": pace, "latest": latest_growth(fund),
        "derived_from": ("Growth starts at where the company is now (last year 60%, its multi-year trend 40%, "
                         "the weaker of revenue and earnings), then slows toward a mature 4–8% a year over about "
                         "10 years — so longer horizons average less. Exit P/E moves from today's toward what the "
                         "market pays for the growth left at the end (about 14 + 1.5 × growth %), never above "
                         "today's. Starting points only: replace them with your own."),
        "history": history_growth(fund),
    }


def scenarios(price: float | None, pe: float | None, assumptions: dict) -> list[dict]:
    """Price in N years = EPS now × (1+g)^N × exit P/E; annual return from today's price."""
    price, pe = _f(price), _f(pe)
    n = max(1, min(20, int(_f(assumptions.get("years")) or 5)))
    out = []
    for case in ("conservative", "base", "optimistic"):
        g = _f((assumptions.get("growth") or {}).get(case))
        xpe = _f((assumptions.get("exit_pe") or {}).get(case))
        row = {"case": case, "growth": g, "exit_pe": xpe, "years": n}
        if price and pe and pe > 0 and g is not None and xpe and xpe > 0 and g > -1:
            eps = price / pe
            target = eps * (1 + g) ** n * xpe
            row.update(eps_now=eps, eps_future=eps * (1 + g) ** n, price_target=target,
                       total_return_pct=(target / price - 1) * 100,
                       annual_return_pct=((target / price) ** (1 / n) - 1) * 100)
        else:
            row["missing"] = [k for k, v in (("price", price), ("P/E", pe if pe and pe > 0 else None),
                                              ("growth", g), ("exit P/E", xpe)) if v is None]
        out.append(row)
    return out


# ── Evaluation ───────────────────────────────────────────────────────────

def judged_gate(name: str, entry: dict | None, threshold: float | None = None) -> dict:
    threshold = threshold if threshold is not None else DEFAULT_PASS[name]
    e = entry or {}
    score = _f(e.get("score"))
    counted = e.get("origin") == "investor" and score is not None
    return {"gate": name, "origin": e.get("origin") or None, "threshold": threshold,
            "score": score, "passed": (score >= threshold) if counted else None,
            "counted": counted, "evidence": e.get("evidence") or "", "risks": e.get("risks") or "",
            "sources": e.get("sources") or [], "confidence": e.get("confidence"),
            "verified_on": e.get("verified_on")}


def evaluate(research: dict | None, fin_gate: dict, *, price: float | None, value_zone: dict | None,
             drafts: dict | None = None) -> dict:
    research = research or {}
    if drafts:
        out = evaluate(research, fin_gate, price=price, value_zone=value_zone)
        pending = [g for g in ("moat", "ceo", "future")
                   if not out["gates"][g].get("counted") and (drafts.get(g) or {}).get("available")]
        if pending:
            trial = dict(research)
            for g in pending:
                # Confirming a draft saves its evidence and the filings as the source.
                trial[g] = {"score": drafts[g]["score"], "origin": "investor",
                            "evidence": drafts[g].get("evidence") or "", "sources": [{"label": "SEC filings"}]}
            would = evaluate(trial, fin_gate, price=price, value_zone=value_zone)
            out["draft_preview"] = {"gates": pending, "status": would["status"],
                                    "scores": {g: drafts[g]["score"] for g in pending}}
            if out["status"] == INSUFFICIENT and not any(out["gates"][g]["passed"] is False for g in GATES):
                labels = ", ".join(GATE_LABELS[g] for g in pending)
                out["reasons"].append(f"Data drafts ready for {labels} — confirm them to count "
                                      f"(with the drafts this reads {would['status']}).")
        return out
    th = {**DEFAULT_PASS, **{k: _f(v) for k, v in (research.get("thresholds") or {}).items() if _f(v) is not None}}
    # Apply the investor-selected financial threshold to the verified score,
    # while preserving the hard red-flag veto.
    financial = dict(fin_gate)
    financial["threshold"] = th["financials"]
    if financial.get("score") is not None and financial.get("passed") is not None:
        financial["passed"] = financial["score"] >= th["financials"] and not financial.get("blocking_flags", financial.get("risks"))
    gates = {"moat": judged_gate("moat", research.get("moat"), th["moat"]),
             "ceo": judged_gate("ceo", research.get("ceo"), th["ceo"]),
             "financials": financial,
             "future": judged_gate("future", research.get("future"), th["future"])}
    reasons = []
    incomplete = [GATE_LABELS[g] for g in GATES if gates[g]["passed"] is None]
    failed = [GATE_LABELS[g] for g in GATES if gates[g]["passed"] is False]

    price = _f(price)
    buy_low, buy_high = _f(research.get("buy_low")), _f(research.get("buy_high"))
    zone_name = ((value_zone or {}).get("zone") or "").lower() or None
    if buy_high:
        in_zone = price is not None and price <= buy_high
        zone_text = (f"Your buy zone: up to ${buy_high:,.2f}" + (f" (from ${buy_low:,.2f})" if buy_low else ""))
        zone_source = "investor"
    elif zone_name:
        in_zone = zone_name in GOOD_ZONES
        top = _f((value_zone or {}).get("accum_top"))
        zone_text = f"{(value_zone or {}).get('source_label') or 'App value zone'}: " \
                    f"{(value_zone or {}).get('zone_label') or zone_name.title()}" + \
                    (f" (Accumulate up to ${top:,.2f})" if top else "")
        zone_source = "value_zone"
    else:
        in_zone, zone_text, zone_source = None, "No buy zone set and no value zone available.", None
    below_floor = bool(buy_low and price is not None and price < buy_low)

    # A judged score with nothing written under it is an opinion, not evidence.
    unsupported = [GATE_LABELS[g] for g in ("moat", "ceo", "future")
                   if gates[g]["passed"] is True and not str(gates[g].get("evidence") or "").strip()
                   and not gates[g].get("sources")]
    if failed:
        status = "DO NOT BUY"                       # any failed pillar, whatever else is true
        reasons.append("Fails the " + ", ".join(failed) + " gate" + ("s" if len(failed) > 1 else "") + ".")
    elif incomplete or unsupported:
        status = INSUFFICIENT
        if incomplete:
            reasons.append("Research incomplete: score " + ", ".join(incomplete) + " before buying.")
        if unsupported:
            reasons.append("No evidence or sources behind " + ", ".join(unsupported)
                           + ". Write down what supports the score.")
    elif price is None:
        status = "HOLD"
        reasons.append("No current price, so the buy zone cannot be checked.")
    elif in_zone is None:
        status = "HOLD"
        reasons.append("All four gates pass, but there is no buy zone to price against. Set one.")
    elif in_zone:
        status = "BUY ZONE"
        reasons.append(f"All four gates pass and ${price:,.2f} is inside the buy zone.")
        if below_floor:
            reasons.append(f"The price is below your zone's floor (${buy_low:,.2f}): re-check that the thesis "
                           f"still holds before buying a fall.")
    else:
        status = "HOLD"
        target = buy_high or _f((value_zone or {}).get("accum_top"))
        reasons.append(f"All four gates pass, but ${price:,.2f} is above the buy zone"
                       + (f" (≤ ${target:,.2f})" if target else "") + ". Hold; do not chase.")
    return {"status": status, "reasons": reasons, "gates": gates, "order": list(GATES),
            "valuation": {"price": price, "in_zone": in_zone, "zone_text": zone_text, "zone_source": zone_source,
                          "buy_low": buy_low, "buy_high": buy_high, "value_zone": zone_name}}


def clean_research(d: dict) -> dict:
    """What may be stored for one ticker. Scores are clamped to 0–10."""
    out = {}
    for g in ("moat", "ceo", "future"):
        e = d.get(g) or {}
        score = _f(e.get("score"))
        srcs = []
        for s in (e.get("sources") or [])[:8]:
            if isinstance(s, str):
                s = {"label": s, "url": s if s.startswith("http") else None}
            url = str(s.get("url") or "").strip()
            srcs.append({"label": str(s.get("label") or url)[:160],
                         "url": url[:400] if url.startswith(("http://", "https://")) else None})
        out[g] = {"score": None if score is None else max(0.0, min(10.0, score)),
                  "evidence": str(e.get("evidence") or "")[:4000], "risks": str(e.get("risks") or "")[:2000],
                  "sources": srcs, "confidence": e.get("confidence") if e.get("confidence") in CONFIDENCE else None,
                  "origin": "investor" if e.get("origin") != "ai_draft" else "ai_draft",
                  "verified_on": str(e.get("verified_on") or date.today().isoformat())[:10]}
    for k in ("buy_low", "buy_high"):
        v = _f(d.get(k))
        out[k] = v if v and v > 0 else None
    a = d.get("assumptions") or {}
    out["assumptions"] = {"years": int(max(1, min(20, _f(a.get("years")) or 5))),
                          "growth": {c: _f((a.get("growth") or {}).get(c)) for c in ("conservative", "base", "optimistic")},
                          "exit_pe": {c: _f((a.get("exit_pe") or {}).get(c)) for c in ("conservative", "base", "optimistic")}}
    out["thesis"] = str(d.get("thesis") or "")[:4000]
    import mcff_history
    out["thesis_checks"] = mcff_history.clean_checks(d.get("thesis_checks"))
    return out
