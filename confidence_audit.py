"""Why each saved valuation has the confidence it has, across a watchlist.

Reads the saved models only (no recompute, no network). Each reason is
sorted into a data gap the app can fix or a property of the business that
genuinely limits how precise a valuation can be.
"""
from __future__ import annotations

from collections import Counter

DATA = "data"          # a missing or unverified input: fixable on our side
BUSINESS = "business"  # the business itself makes the value uncertain
REVIEW = "review"

RULES = (
    ("fallback for beta or the treasury", DATA, "Live beta or 10-year Treasury yield was unavailable."),
    ("share count or split basis", DATA, "Share count or split history not yet verified from a filing."),
    ("diluted and current share", DATA, "Check quarter-average diluted shares against outstanding shares on the filing date."),
    ("original filing provenance", DATA, "Some of the last four quarters lack an original filing link."),
    ("stock-based compensation is incomplete", DATA, "Stock pay missing from the filed quarters."),
    ("debt composition", DATA, "Debt total not verified from the filing."),
    ("operating income or stock pay is incomplete", DATA, "Filed operating income is incomplete."),
    ("capitalized software", DATA, "Capitalized software spending is incomplete."),
    ("equity-bridge reconciliation", DATA, "Marketable securities need reconciling with investment income."),
    ("recent filed financials", DATA, "No recent filing loaded."),
    ("four consecutive", DATA, "Fewer than four comparable filed quarters."),
    ("forecast recovery", BUSINESS, "Free cash flow after stock pay is negative today."),
    ("improvement in margins", BUSINESS, "Operating profit is negative today."),
    ("terminal forecast", BUSINESS, "Most of the value sits beyond the 10-year forecast."),
    ("scenario spread", BUSINESS, "Bear and bull outcomes are far apart."),
    ("specialized equity estimate", BUSINESS, "Financial-company model needs a second method to agree."),
)


def classify(reason: str) -> tuple[str, str]:
    low = (reason or "").lower()
    for needle, kind, plain in RULES:
        if needle in low:
            return kind, plain
    return REVIEW, reason


def audit(points: dict) -> dict:
    """points: {ticker: saved model point or None}."""
    rows, counts = [], Counter()
    for ticker, p in points.items():
        if not p:
            rows.append({"ticker": ticker, "level": None, "reasons": [], "as_of": None, "data_gaps": 0})
            continue
        conf = p.get("confidence") or {}
        reasons = []
        for r in conf.get("reasons") or []:
            kind, plain = classify(r)
            reasons.append({"kind": kind, "text": plain, "raw": r})
            counts[(kind, plain)] += 1
        gaps = sum(1 for r in reasons if r["kind"] == DATA)
        only_data = bool(reasons) and gaps == len(reasons)
        rows.append({"ticker": ticker, "level": conf.get("level"), "reasons": reasons,
                     "as_of": p.get("created_at"), "data_gaps": gaps, "fixable": only_data})
    order = {"low": 0, None: 1, "medium": 2, "high": 3}
    rows.sort(key=lambda r: (order.get(r["level"], 1), -r["data_gaps"], r["ticker"]))
    total = len(rows)
    summary = [{"kind": k, "text": t, "count": n, "share": n / total if total else 0}
               for (k, t), n in counts.most_common()]
    return {"rows": rows, "summary": summary, "total": total,
            "low": sum(1 for r in rows if r["level"] == "low"),
            "unlocked": sum(1 for r in rows if r["level"] in ("medium", "high")),
            "missing": sum(1 for r in rows if r["level"] is None),
            "fixable": sum(1 for r in rows if r.get("fixable"))}
