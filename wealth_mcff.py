"""M.C.F.F. investment engine: Moat → CEO → Financials → Future.

Four gates, evaluated in that order. Each carries a score out of 10, the
evidence behind it, sources, risks, a confidence level and the date it was
last checked, and says where it came from:

- Financials is VERIFIED: scored from the Fundamentals Engine scorecard,
  which reads the company's SEC filings (TTM figures from Finnhub where
  noted). The score is the scorecard's own percentage on a 10-point scale.
- Moat, CEO and Future are judgments. The investor scores them. A drafted
  write-up (from the AI) is labeled INTERPRETATION and does not count toward
  a gate until the investor confirms the dated, sourced revision.

Only valuation_view.decision_zone can authorize an entry, after this
evaluation and a current model agree with the investor's price limits.
"""
from __future__ import annotations

import os

import mcff_policy as policy
import financial_consistency as consistency
import mcff_periods as periods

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
_f = policy.number

# ── Financials: verified ─────────────────────────────────────────────────

def _stable_facts(obj):
    """A retrieval is not a change in the financial facts being reviewed."""
    if isinstance(obj, dict):
        return {k: _stable_facts(v) for k, v in obj.items() if k != "retrieved_at"}
    if isinstance(obj, list):
        return [_stable_facts(v) for v in obj]
    return obj


def financials_gate(fund: dict | None, *, fetched_at: str | None = None, threshold: float | None = None, evidence_mode=None, today=None) -> dict:
    """Preserve existing Fundamentals score; fail closed when provenance is insufficient."""
    threshold = threshold if threshold is not None else DEFAULT_PASS["financials"]
    base = {"gate": "financials", "origin": "verified", "threshold": threshold}
    fund = fund or {}
    mode = (evidence_mode or os.getenv("MCFF_EVIDENCE_MODE", "shadow")).lower()
    if mode not in ("legacy", "shadow", "strict"):
        mode = "shadow"
    report = fund.get("reconciliation") if mode != "legacy" else None
    rubric = fund.get("industry_rubric") or {}
    assessment = consistency.audit(fund)
    base["financial_consistency"] = assessment
    from research_monitor import disclosures
    material = disclosures(fund, days=400, today=today)
    base.update(disclosures=material[-12:],
                earned_points=_f(fund.get("total_earned")), available_points=_f(fund.get("total_possible")),
                possible_points=_f(rubric.get("possible_points")))
    import mcff_intelligence
    base["research_context"] = mcff_intelligence.context(fund, today=today)
    base.update(evidence_mode=mode, reconciliation=report, retrieved_at=fetched_at, unscored=[],
                industry_rubric=rubric or None)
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
    base.update(blocking_flags=flags, verified_on=policy.fetched_day(fetched_at),
                latest_period_end=later.isoformat() if later else None,
                latest_filing=report.get("latest_filed_at") if report else (later.isoformat() if later else None))
    if material:
        base["latest_filing"] = max(base.get("latest_filing") or "", material[-1]["filed"])
    if fund.get("error") or fund.get("score_percent") is None:
        return {**base, "score": None, "passed": False if flags else None, "confidence": None,
                "evidence": [], "risks": flags, "sources": [],
                "note": (fund or {}).get("verdict_reason") or "No scored Fundamentals Engine evidence."}
    pct = _f(fund.get("score_percent"))
    scored = _f(fund.get("scored_metrics"))
    total = _f(fund.get("total_metrics"))
    if (pct is None or not 0 <= pct <= 100 or scored is None or total is None or
            not scored.is_integer() or not total.is_integer() or not 0 < scored <= total):
        return {**base, "score": None, "passed": False if flags else None, "confidence": "low",
                "evidence": [], "risks": flags, "sources": [],
                "note": "Invalid or incomplete metric coverage; financial gate not scored."}
    coverage = scored / total
    evidence = []
    for sec in fund.get("sections") or []:
        for row in sec.get("rows") or []:
            item = {"section": sec.get("name"), "label": row.get("label"), "value": row.get("value"),
                    "passed": row.get("passed")}
            if mode != "legacy":
                item.update({k: row.get(k) for k in ("key", "earned", "avail", "points", "metadata", "working")})
                item["status"] = ("N/A" if row.get("not_used") else "MISSING" if row.get("passed") is None
                                  else (row.get("metadata") or {}).get("evidence_status", "ESTIMATED"))
            if row.get("passed") is not True and row.get("passed") is not False and row.get("passed") != "partial":
                base["unscored"].append(dict(item, reason=row.get("not_used")))
                continue
            evidence.append(item)
    if not evidence:
        return {**base, "score": None, "passed": False if flags else None, "confidence": "low",
                "evidence": [], "risks": flags, "sources": [],
                "note": "No individually verified financial metrics; score withheld."}
    score = round(pct / 10, 1)
    confidence = "high" if coverage >= 0.85 else "medium" if coverage >= 0.6 else "low"
    # Low coverage may describe a partial company filing; it cannot pass the investment gate.
    passed = False if flags else (score >= threshold if coverage >= 0.6 else None)
    # Re-fetching identical facts must not expire an approval. New facts must.
    blocked = list((report or {}).get("blocked_rows") or [])
    blocked.extend(assessment["blocking"])
    if report and (report.get("security") != fund.get("ticker") or report.get("version") != 2):
        blocked = ["invalid security or evidence version"]
    if mode == "strict" and (not report or len(evidence) != scored or
            any(e.get("status") not in ("VERIFIED", "DERIVED") for e in evidence)):
        blocked = blocked or ["incomplete provenance"]
    if report and any(e.get("status") == "ESTIMATED" for e in evidence) and confidence == "high":
        confidence = "medium"
    if fund.get("scorecard_version") and not rubric:
        blocked = list(blocked) + ["cached scorecard requires the new industry rubric; refresh filings"]
    if rubric and not rubric.get("eligible"):
        gaps = rubric.get("missing_required", []) + rubric.get("unverified_required", [])
        if rubric.get("blocked_rows"):
            gaps = list(dict.fromkeys([*gaps, *rubric["blocked_rows"]]))
        if rubric.get("kind") == "unsupported":
            gaps = [*gaps, "unsupported security"]
        if (rubric.get("coverage") or 0) < .6:
            gaps = [*gaps, "less than 60% applicable evidence coverage"]
        blocked = list(blocked) + ["industry rubric incomplete: " + (", ".join(gaps) or "required evidence unavailable")]
    if blocked:
        confidence = "low"
        if not flags:
            passed = None
        warnings.append("Financial evidence needs review (" + ", ".join(blocked) + ").")
    basis = [fund.get("ticker"), fund.get("scorecard_version"), base["latest_filing"],
             pct, scored, total, evidence, flags, warnings]
    if rubric:
        basis.append(rubric)
    if report:
        basis.extend([base["latest_period_end"], report])
    base["basis"] = policy.digest(_stable_facts(basis))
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
            "business_type": fund.get("business_type") or "standard",
            "note": " ".join(x for x in (
                fund.get("business_note"),
                ("Financial evidence coverage is below 60%; gate cannot pass." if coverage < 0.6
                 else "A live filed red flag fails this gate regardless of score." if flags else
                 warnings[-1] if blocked else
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
    if isinstance(flag, str) or flag.get("key") not in CATCH_UP_FLAGS or not later:
        return False
    m = _re.search(r"Filed (\d{4}-\d{2}-\d{2})", flag.get("label") or "")
    if not m:
        return False
    filed = policy.day(m.group(1))
    return bool(filed and (later - filed).days > 180)


GATE_FAIL_FLAGS = {"restated_financials", "bankruptcy_filing", "delisting_notice", "late_filing",
                   "income_positive_fcf_negative"}


def history_growth(fund: dict | None) -> dict:
    """Compound annual growth of revenue, net income and free cash flow over
    the years the filings cover (newest row first in the history table)."""
    rows = periods.annual_rows(fund)
    out = {}
    for key, name in (("revenue_num", "revenue"), ("net_income_num", "net_income"), ("fcf_num", "fcf")):
        vals = [(r, _f(r.get(key))) for r in rows if _f(r.get(key)) is not None]
        if len(vals) < 2 or vals[0][0] is not rows[0]:
            continue
        (y0, new), (y1, old) = vals[0], vals[-1]
        years = periods.years_between(y0, y1) or 0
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
    out = {}
    for key, name in (("revenue_num", "revenue"), ("net_income_num", "net_income")):
        vals = periods.consecutive(fund, key)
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

def judged_gate(name, entry, threshold=None, *, basis=None, latest=None, today=None):
    threshold = threshold if threshold is not None else DEFAULT_PASS[name]
    e = entry if isinstance(entry, dict) else {}
    score = _f(e.get("score"))
    issue = policy.review_issue(name, e, basis, latest, today=today)
    counted = issue is None
    return {"gate": name, "origin": e.get("origin") or None, "threshold": threshold,
            "score": score, "passed": (score >= threshold) if counted else None,
            "counted": counted, "review_issue": issue, "evidence": e.get("evidence") or "", "risks": e.get("risks") or "",
            "sources": e.get("sources") or [], "confidence": e.get("confidence"),
            "verified_on": e.get("verified_on")}


def _provisional(gates, research, drafts, th):
    """Plain what-if for gates that do not count yet. Never changes a gate's pass/fail or the status:
    it only says what the saved or drafted score would do if you verified and confirmed it as it stands."""
    parts, would_fail, unknown = [], False, False
    for g in policy.JUDGED:
        gate = gates[g]
        if gate["counted"]:
            parts.append(f"{GATE_LABELS[g]} {'passes' if gate['passed'] else 'fails'} (confirmed {gate['score']:.1f}, needs {th[g]:.1f})")
            would_fail = would_fail or gate["passed"] is False
            continue
        saved = _f((research.get(g) or {}).get("score"))
        draft = _f(((drafts or {}).get(g) or {}).get("score")) if ((drafts or {}).get(g) or {}).get("available") else None
        score = saved if saved is not None else draft
        gate["next_step"] = ("To count it: " + gate["review_issue"]) if gate.get("review_issue") and saved is not None else \
            "To count it: save a score, your reason, a document link and the date you checked it, then confirm."
        if score is None:
            unknown = True
            parts.append(f"{GATE_LABELS[g]} has no score yet")
            continue
        ok = score >= th[g]
        gate["preview"] = {"score": score, "threshold": th[g], "would_pass": ok}
        parts.append(f"{GATE_LABELS[g]} {score:.1f} would {'pass' if ok else 'fail'} (needs {th[g]:.1f})")
        would_fail = would_fail or not ok
    fin = gates["financials"]
    if fin.get("passed") is False:
        return None
    if all(gates[g]["counted"] for g in policy.JUDGED):
        return None
    head = "Not counted yet. If you verified and confirmed these as they stand: "
    tail = (" The stock would still fail." if would_fail else
            " Nothing there would fail it, but the missing gates must be confirmed first." if not unknown else
            " Some gates still have no score.")
    return {"text": head + "; ".join(parts) + "." + tail, "would_fail": would_fail, "unknown": unknown}


def evaluate(research: dict | None, fin_gate: dict, *, price: float | None, value_zone: dict | None,
             drafts: dict | None = None, today=None) -> dict:
    research = research or {}
    th = dict(DEFAULT_PASS)
    for key, value in (research.get("thresholds") or {}).items():
        n = _f(value)
        if key in th and n is not None and 0 <= n <= 10:
            th[key] = n
    financial = dict(fin_gate)
    financial["threshold"] = th["financials"]
    score = _f(financial.get("score"))
    if financial.get("blocking_flags", financial.get("risks")):
        financial["passed"] = False
    elif (financial.get("passed") is None or score is None or not 0 <= score <= 10
          or not policy.current(financial.get("verified_on"), today=today) or not financial.get("basis")
          or not financial.get("evidence")):
        financial["passed"] = None
        if score is not None and not policy.current(financial.get("verified_on"), today=today):
            financial["note"] = "Refresh financial evidence before relying on this score."
    else:
        financial["passed"] = score >= th["financials"]
    basis = financial.get("basis")
    gates = {g: financial if g == "financials" else
             judged_gate(g, research.get(g), th[g], basis=basis, latest=financial.get("latest_filing"), today=today)
             for g in GATES}
    failed = [GATE_LABELS[g] for g in GATES if gates[g]["passed"] is False]
    incomplete = [GATE_LABELS[g] for g in GATES if gates[g]["passed"] is None]
    provisional = _provisional(gates, research, drafts, th)
    price = _f(price)
    low, high = _f(research.get("buy_low")), _f(research.get("buy_high"))
    if failed:
        status, reason = "DO NOT BUY", "Fails the " + ", ".join(failed) + " gate."
    elif incomplete:
        status, reason = INSUFFICIENT, "Research incomplete: review " + ", ".join(incomplete) + " before buying."
    else:
        status = "HOLD"
        if not high:
            reason = "Set your maximum purchase price."
        elif price and price > high:
            reason = f"Above your maximum of ${high:,.2f}. Hold and do not chase."
        elif low and price and price < low:
            reason = "Below your floor. Review the thesis before buying."
        else:
            reason = "A current intrinsic valuation is required."
    result = {"status": status, "reasons": [reason], "gates": gates, "order": list(GATES),
              "quality_revision": policy.digest([basis, th, [research.get(g) for g in policy.JUDGED]]),
              "valuation": {"price": price, "in_zone": None, "zone_text": reason, "zone_source": None,
                            "buy_low": low, "buy_high": high, "investor_high": high,
                            "value_zone": (value_zone or {}).get("zone")}}
    if provisional:
        result["provisional"] = provisional
    pending = [g for g in policy.JUDGED if (research.get(g) or {}).get("score") is None
               and ((drafts or {}).get(g) or {}).get("available")]
    if pending:
        result["draft_preview"] = {"gates": pending, "scores": {g: drafts[g]["score"] for g in pending}}
        if status == INSUFFICIENT:
            result["reasons"].append("Data drafts ready for review. Save and confirm each gate separately.")
    return result


def clean_research(d: dict) -> dict:
    """Normalize untrusted form data. A regular save can only create drafts."""
    out = {}
    for g in policy.JUDGED:
        e = d.get(g) or {}
        score = _f(e.get("score"))
        srcs = []
        for s in (e.get("sources") or [])[:8]:
            if isinstance(s, str):
                s = {"label": s, "url": s}
            if isinstance(s, dict):
                url = str(s.get("url") or "").strip()
                srcs.append({"label": str(s.get("label") or url)[:160], "url": policy.source_url(url)})
        origin = "ai_draft" if e.get("drafted_by_ai") or e.get("origin") == "ai_draft" else "draft"
        out[g] = {"score": score if score is not None and 0 <= score <= 10 else None,
                  "evidence": str(e.get("evidence") or "")[:4000], "risks": str(e.get("risks") or "")[:2000],
                  "sources": srcs, "confidence": e.get("confidence") if e.get("confidence") in CONFIDENCE else None,
                  "origin": origin, "verified_on": e.get("verified_on") if policy.day(e.get("verified_on")) else None}
        for key in ("drafted_by_ai", "drafted_by_data"):
            if e.get(key) is True or (key == "drafted_by_ai" and origin == "ai_draft"):
                out[g][key] = True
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


def save_edits(previous, body):
    """Patch only submitted fields. Ignore client assertions of approval."""
    if not isinstance(body, dict):
        raise ValueError("Expected a research object.")
    data = {k: v for k, v in previous.items() if k != "updated_at"}
    for g in policy.JUDGED:
        if g not in body:
            continue
        entry = body[g]
        if not isinstance(entry, dict) or not isinstance(entry.get("sources", []), list):
            raise ValueError(f"Invalid {GATE_LABELS[g]} draft.")
        score = _f(entry.get("score"))
        if entry.get("score") is not None and (score is None or not 0 <= score <= 10):
            raise ValueError("Scores must be between 0 and 10.")
        if entry.get("verified_on") and not policy.day(entry["verified_on"]):
            raise ValueError("Enter a valid verification date.")
        if any(not isinstance(entry.get(k, ""), str) for k in ("evidence", "risks")):
            raise ValueError("Evidence and risks must be text.")
        old = previous.get(g) or {}
        candidate = clean_research({g: entry})[g]
        for key in ("drafted_by_ai", "drafted_by_data"):
            if old.get(key):
                candidate[key] = True
        if policy.revision(g, old, None) != policy.revision(g, candidate, None):
            data[g] = candidate
    for k in ("buy_low", "buy_high"):
        if k in body:
            value = _f(body[k])
            if body[k] is not None and (value is None or value <= 0):
                raise ValueError("Buy limits must be positive, finite prices.")
            data[k] = value
    low, high = data.get("buy_low"), data.get("buy_high")
    if ("buy_low" in body or "buy_high" in body) and low is not None and (high is None or low > high):
        raise ValueError("Set a maximum buy price at or above your floor.")
    if "assumptions" in body:
        a = body["assumptions"]
        if not isinstance(a, dict) or any(not isinstance(a.get(k, {}), dict) for k in ("growth", "exit_pe")):
            raise ValueError("Invalid scenario inputs.")
        for key in ("growth", "exit_pe"):
            for value in a.get(key, {}).values():
                if value is not None and (_f(value) is None or abs(_f(value)) > 1e6):
                    raise ValueError("Scenario inputs must be finite and within range.")
    for k in ("thesis", "assumptions", "thesis_checks"):
        if k in body:
            data[k] = clean_research({k: body[k]})[k]
    return data


def attach_events(fin, event):
    """A corrected or newly verified release invalidates earlier approvals."""
    if event and fin.get("basis"):
        fin["basis"] = policy.digest([fin["basis"], event["revision"]])
        fin["latest_filing"] = max(fin.get("latest_filing") or "", event["date"])
    return fin
