"""M.C.F.F. 2.0 (Project Apex, phase 4): score history, quarterly
reassessment, thesis checks and alerts.

The four-gate rule itself lives in ``wealth_mcff.evaluate`` and is unchanged:
any failed pillar is DO NOT BUY. This module watches it over time.

* History: one snapshot per change of status or score, per user and ticker.
* Reassessment: a judged gate is due for review a quarter after it was last
  verified, or as soon as a newer fiscal year is filed than the one it saw.
* Thesis checks: the investor's own tripwires ("gross margin stays above
  40%"), tested against the latest filed year.
* Alerts: what changed for the worse since the last snapshot, plus broken
  tripwires and overdue reviews.

Quality only. Nothing here reads price targets, fair value or cost basis.
"""
from __future__ import annotations

from datetime import date, datetime, timezone
import mcff_periods as periods

import wealth_mcff as mc
from mcff_policy import JUDGED, REVIEW_DAYS

KEEP = 60                    # snapshots kept per ticker
SCORE_DROP = 1.0             # a fall this large is worth an alert

METRICS = {
    "revenue_growth": {"label": "Revenue growth", "unit": "%"},
    "gross_margin": {"label": "Gross margin", "unit": "%"},
    "operating_margin": {"label": "Operating margin", "unit": "%"},
    "net_margin": {"label": "Net margin", "unit": "%"},
    "fcf_margin": {"label": "Free cash flow margin", "unit": "%"},
    "roic": {"label": "ROIC", "unit": "%"},
    "sbc_revenue": {"label": "Stock comp ÷ revenue", "unit": "%"},
}
OPS = {"min": "at least", "max": "at most"}


def _f(v):
    return mc._f(v)


def _ratio(v):
    """Margins arrive as ratios; a few providers send percents."""
    v = _f(v)
    if v is None:
        return None
    return v / 100 if abs(v) > 1.5 else v


def _day(v) -> date | None:
    try:
        return date.fromisoformat(str(v)[:10])
    except (TypeError, ValueError):
        return None


# ── snapshots ──────────────────────────────────────────────────────────────
def snapshot(evaluation: dict, *, source: str, now: datetime | None = None, fund: dict | None = None) -> dict:
    now = now or datetime.now(timezone.utc)
    gates = evaluation.get("gates") or {}
    snap = {"at": now.isoformat(timespec="seconds"), "date": now.date().isoformat(), "source": source,
            "status": evaluation.get("status"), "quality_revision": evaluation.get("quality_revision"),
            "scores": {g: (gates.get(g) or {}).get("score") if (gates.get(g) or {}).get("counted", g == "financials")
                       else None for g in mc.GATES},
            "passed": {g: (gates.get(g) or {}).get("passed") for g in mc.GATES},
            "thresholds": {g: (gates.get(g) or {}).get("threshold") for g in mc.GATES},
            "review_issues": {g: (gates.get(g) or {}).get("review_issue") for g in mc.GATES},
            "rubric_version": ((gates.get("financials") or {}).get("industry_rubric") or {}).get("version")}
    if fund is not None:
        # The filed figures the Financials gate saw, so a later snapshot can say what moved.
        snap["metrics"] = {k: v for k, v in (metrics(fund).get("values") or {}).items() if v is not None}
        snap["filing"] = (gates.get("financials") or {}).get("latest_filing") or latest_filing(fund)
    return snap


def _same(a: dict, b: dict) -> bool:
    return all(a.get(k) == b.get(k) for k in ("status", "scores", "passed", "quality_revision"))


def append(history: list | None, snap: dict, *, force: bool = False) -> tuple[list, bool]:
    """Add the snapshot unless nothing moved since the last one. ``force``
    keeps it anyway: a reassessment after an earnings release is part of the
    record even when it changed nothing."""
    hist = list(history or [])
    if hist and _same(hist[-1], snap) and not force:
        return hist, False
    if hist and force and _same(hist[-1], snap):
        snap = {**snap, "unchanged": True}
    hist.append(snap)
    return hist[-KEEP:], True


def explain(prev: dict | None, cur: dict) -> dict:
    """Why an assessment moved, or why it did not, from the two snapshots.

    Only the Financials gate is re-scored by the app (from filings). Moat,
    CEO and Future are the investor's judgment: when they did not move, the
    explanation says so rather than implying they were re-checked.
    """
    why, changed = [], False
    if not prev:
        return {"changed": True, "summary": f"First assessment: {cur.get('status')}.", "why": []}
    if prev.get("status") != cur.get("status"):
        changed = True
        why.append(f"Status {prev.get('status')} → {cur.get('status')}.")
    ps, cs = prev.get("scores") or {}, cur.get("scores") or {}
    pp, cp = prev.get("passed") or {}, cur.get("passed") or {}
    for g in mc.GATES:
        a, b = ps.get(g), cs.get(g)
        if a is not None and b is not None and abs(a - b) >= 0.05:
            changed = True
            why.append(f"{mc.GATE_LABELS[g]} {a:.1f} → {b:.1f}.")
        if pp.get(g) is not None and cp.get(g) is None:
            changed = True
            why.append(f"{mc.GATE_LABELS[g]} requires a fresh review; previous grade retained in history.")
        elif pp.get(g) is None and cp.get(g) is not None:
            changed = True
            why.append(f"{mc.GATE_LABELS[g]} now has a reviewed result.")
        if pp.get(g) is not cp.get(g) and cp.get(g) is not None and pp.get(g) is not None:
            changed = True
            why.append(f"{mc.GATE_LABELS[g]} {'now passes' if cp.get(g) else 'now fails'}.")
    pm, cm = prev.get("metrics") or {}, cur.get("metrics") or {}
    moves = []
    for k, meta in METRICS.items():
        a, b = pm.get(k), cm.get(k)
        if a is not None and b is not None and abs(a - b) >= 0.005:
            moves.append(f"{meta['label']} {a * 100:.1f}% → {b * 100:.1f}%")
    if moves:
        why.append("Filed figures: " + "; ".join(moves[:4]) + ".")
    if cur.get("quality_revision") and prev.get("quality_revision") and cur["quality_revision"] != prev["quality_revision"]:
        why.append("The evidence or review revision changed.")
    if cur.get("filing") and cur.get("filing") == prev.get("filing"):
        why.append(f"No newer financial evidence date than {cur['filing']} was recorded.")
    if not changed:
        summary = f"Unchanged at {cur.get('status')}" + (" — the new figures did not move any gate." if moves else ".")
    else:
        summary = "; ".join(w for w in why if not w.startswith("Filed figures") and not w.startswith("No newer"))
    why.append("Moat, CEO and Future are your judgment and are not re-scored automatically.")
    return {"changed": changed, "summary": summary, "why": why}


def series(history: list | None) -> dict:
    """Per-gate score lines for the sparklines."""
    hist = history or []
    return {g: [{"date": h["date"], "score": (h.get("scores") or {}).get(g)} for h in hist] for g in mc.GATES}


# ── reassessment ───────────────────────────────────────────────────────────
def latest_filing(fund: dict | None) -> str | None:
    if (fund or {}).get("reconciliation"):
        return fund["reconciliation"].get("latest_filed_at")
    ends = [r.get("period_end") for r in ((fund or {}).get("history") or []) if r.get("period_end")]
    ends += list((fund or {}).get("fiscal_period_ends") or [])
    days = [d for d in (_day(e) for e in ends) if d]
    return max(days).isoformat() if days else None


def reassessment(research: dict | None, fund: dict | None, *, today: date | None = None) -> dict:
    today = today or date.today()
    filed = _day(latest_filing(fund))
    rows = []
    for g in JUDGED:
        e = (research or {}).get(g) or {}
        if e.get("origin") != "investor" or _f(e.get("score")) is None:
            continue
        seen = _day(e.get("verified_on"))
        age = (today - seen).days if seen else None
        why = None
        if seen is None:
            why = "never dated"
        elif age < 0:
            why = "verification date is in the future"
        elif filed and filed > seen:
            why = (f"a newer filing ({filed.isoformat()}) was recorded after you scored it"
                   if (fund or {}).get("reconciliation") else
                   f"a newer fiscal year ({filed.isoformat()}) was filed after you scored it")
        elif age is not None and age > REVIEW_DAYS:
            why = f"last verified {age} days ago"
        due_on = (seen.toordinal() + REVIEW_DAYS) if seen and age >= 0 else None
        rows.append({"gate": g, "label": mc.GATE_LABELS[g], "verified_on": seen.isoformat() if seen else None,
                     "age_days": age, "due": why is not None, "why": why,
                     "next_review": date.fromordinal(due_on).isoformat() if due_on else None})
    due = [r for r in rows if r["due"]]
    return {"rows": rows, "due": len(due), "latest_filing": filed.isoformat() if filed else None,
            "line": ("Reassess " + ", ".join(r["label"] for r in due) + " — " + due[0]["why"] + "."
                     if due else ("All judged gates are current." if rows else None))}


# ── thesis checks ──────────────────────────────────────────────────────────
def metrics(fund: dict | None) -> dict:
    hist = periods.annual_rows(fund)
    cur = hist[0] if hist else {}
    prev = hist[1] if len(hist) > 1 and periods.years_between(cur, hist[1]) == 1 else {}
    # Only old, untyped snapshots used both conventions.
    ratio = _f if cur.get("ratio_unit") == "ratio" else _ratio
    rev, rev0 = _f(cur.get("revenue_num")), _f(prev.get("revenue_num"))
    fcf = _f(cur.get("fcf_num"))
    sbc = _f(cur.get("sbc_num"))
    out = {
        "revenue_growth": (rev / rev0 - 1) if rev is not None and rev0 and rev0 > 0 else None,
        "gross_margin": ratio(cur.get("gross_margin_num")),
        "operating_margin": ratio(cur.get("operating_margin_num")),
        "net_margin": ratio(cur.get("net_margin_num")),
        "fcf_margin": (fcf / rev) if fcf is not None and rev else None,
        "roic": ratio(cur.get("roic_num")) if cur.get("roic_num") is not None else periods.score_ratio(fund, "roic"),
        "sbc_revenue": (sbc / rev) if sbc is not None and rev else None,
    }
    return {"values": out, "period_end": cur.get("period_end")}


def clean_checks(raw) -> list[dict]:
    out = []
    for c in (raw or [])[:12]:
        if not isinstance(c, dict):
            continue
        m, op, v = c.get("metric"), c.get("op"), _f(c.get("value"))
        if m not in METRICS or op not in OPS or v is None or not -100 <= v <= 1000:
            continue
        out.append({"metric": m, "op": op, "value": round(v, 2), "note": str(c.get("note") or "")[:200]})
    return out


def run_checks(checks: list | None, fund: dict | None) -> list[dict]:
    m = metrics(fund)
    rows = []
    for c in checks or []:
        actual = m["values"].get(c["metric"])
        limit = c["value"] / 100
        ok = None if actual is None else (actual >= limit if c["op"] == "min" else actual <= limit)
        meta = METRICS[c["metric"]]
        rows.append({**c, "label": meta["label"], "actual": actual,
                     "actual_fmt": f"{actual * 100:.1f}%" if actual is not None else "—",
                     "rule": f"{meta['label']} {OPS[c['op']]} {c['value']:g}%", "ok": ok,
                     "period_end": m["period_end"]})
    return rows


# ── alerts ─────────────────────────────────────────────────────────────────
STATUS_RANK = {"BUY ZONE": 0, "HOLD": 1, "INSUFFICIENT EVIDENCE": 2, "DO NOT BUY": 3}


def alerts(history: list | None, evaluation: dict, checks: list[dict], review: dict) -> list[dict]:
    out = []
    hist = history or []
    now = snapshot(evaluation, source="now")
    # Compare with the last snapshot that differs from now (the record may already include now).
    prev = next((h for h in reversed(hist) if not _same(h, now)), None)
    if prev:
        for g in mc.GATES:
            # The edit immediately preceding confirmation is unscored. Look past
            # it to the last actual decision on this gate.
            prior = next((h for h in reversed(hist) if not _same(h, now)
                          and (h.get("passed") or {}).get(g) is not None), prev)
            a, b = (prior.get("passed") or {}).get(g), (now.get("passed") or {}).get(g)
            if a is True and b is False:
                out.append({"level": "high", "kind": "gate", "gate": g,
                            "text": f"{mc.GATE_LABELS[g]} now fails (passed on {prior['date']})."})
                continue
            sa, sb = (prior.get("scores") or {}).get(g), (now.get("scores") or {}).get(g)
            if sa is not None and sb is not None and sa - sb >= SCORE_DROP:
                out.append({"level": "warn", "kind": "score", "gate": g,
                            "text": f"{mc.GATE_LABELS[g]} fell {sa:.1f} → {sb:.1f} since {prior['date']}."})
        ra, rb = STATUS_RANK.get(prev.get("status"), 9), STATUS_RANK.get(now.get("status"), 9)
        if rb > ra:
            out.append({"level": "high" if now["status"] == "DO NOT BUY" else "warn", "kind": "status",
                        "text": f"Status moved {prev.get('status')} → {now['status']} since {prev['date']}."})
    for c in checks:
        if c["ok"] is False:
            out.append({"level": "high", "kind": "thesis",
                        "text": f"Thesis check broken: {c['rule']} — latest year {c['actual_fmt']}."})
    if review.get("due"):
        out.append({"level": "info", "kind": "review", "text": review["line"]})
    return out


def build(history: list | None, evaluation: dict, research: dict | None, fund: dict | None,
          *, today: date | None = None) -> dict:
    """Everything the M.C.F.F. 2.0 card shows. Never raises."""
    try:
        review = reassessment(research, fund, today=today)
        for row in review["rows"]:
            issue = ((evaluation.get("gates") or {}).get(row["gate"]) or {}).get("review_issue")
            if issue and not row["due"]:
                row.update(due=True, why=issue)
        due = [r for r in review["rows"] if r["due"]]
        if due:
            review.update(due=len(due), line="Reassess " + ", ".join(r["label"] for r in due) + " — " + due[0]["why"])
        checks = run_checks((research or {}).get("thesis_checks"), fund)
        hist = history or []
        changes = [{"date": b.get("date"), "source": b.get("source"), "status": b.get("status"), **explain(a, b)}
                   for a, b in zip(hist, hist[1:])][-6:][::-1]
        return {"available": True, "history": hist[-KEEP:], "series": series(history), "changes": changes,
                "review": review, "checks": checks, "alerts": alerts(history, evaluation, checks, review),
                "metrics": metrics(fund), "metric_labels": {k: v["label"] for k, v in METRICS.items()},
                "peers": {"available": False,
                          "note": "Competitor comparison needs a peer list and fundamentals for each peer, which would use "
                                  "a large share of the free FMP plan's 250 calls a day. Not built yet."}}
    except Exception as exc:                                  # never break the panel
        return {"available": False, "note": f"History unavailable ({type(exc).__name__})."}
