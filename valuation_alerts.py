"""Valuation alert events, from two states of the same decision. Pure and deterministic.

A state is {zone, entry_hit, compromised, fair, evidence}. Alerts fire on a change of
state, never on a level, and each kind waits out a cooldown so a price hovering on a
boundary cannot send a message every few minutes. The first reading only sets the baseline.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import buy_decision as bd

ATTRACTIVE = ("load", "strong", "accumulate", "starter")
COOLDOWN = timedelta(days=3)
MATERIAL_VALUE_MOVE = 0.10
LABELS = {k: v[0] for k, v in bd.VERDICTS.items()}


def state(d):
    """The part of a decision the alerts compare."""
    fair = d.get("fair_value") if d.get("fair_value") is not None else d.get("central")
    policy = d.get("entry_policy") or {}
    from valuation_policy import verified_entry
    eligible = verified_entry(policy, d.get("price"))
    zone = d.get("verdict")
    if zone in ATTRACTIVE and not eligible:
        zone = "withheld"
    return {"zone": zone, "entry_hit": bool(eligible and d.get("entry_20") and d.get("price") and d["price"] <= d["entry_20"]),
            "compromised": bool(d.get("thesis_compromised") or d.get("verdict") == "quality"),
            "fair": fair}


def events(prev, now, *, evidence_changed=False):
    """[{kind, title, body}] for what changed from prev to now. Empty on the first reading."""
    if not prev or not now or now.get("zone") in (None, "nodata", "withheld"):
        return []
    out = []
    pz, nz = prev.get("zone"), now["zone"]
    if now["compromised"] and not prev.get("compromised"):
        out.append(("thesis", "Thesis compromised", "A quality check no longer passes. A lower price does not fix a weaker business."))
    elif nz in ATTRACTIVE and (pz not in ATTRACTIVE or bd.ORDER.get(nz, 9) < bd.ORDER.get(pz, 9)):
        out.append(("zone", f"Now in {LABELS.get(nz, nz)}",
                    f"Moved from {LABELS.get(pz, pz)} to {LABELS.get(nz, nz)}."))
    elif pz in ATTRACTIVE and nz in ("overvalued", "watch"):
        out.append(("zone", f"Attractive to {LABELS.get(nz, nz)}",
                    f"Moved from {LABELS.get(pz, pz)} to {LABELS.get(nz, nz)}: the price no longer offers the return you require."))
    if now["entry_hit"] and not prev.get("entry_hit"):
        out.append(("entry", "20% entry price reached",
                    "The price is at or below the level that would return 20% a year on the model's projection."))
    pf, nf = prev.get("fair"), now.get("fair")
    if evidence_changed and pf and nf and pf > 0 and abs(nf / pf - 1) >= MATERIAL_VALUE_MOVE:
        out.append(("value", f"Fair value {'up' if nf > pf else 'down'} {abs(nf / pf - 1) * 100:.0f}%",
                    f"New filed results moved fair value from ${pf:,.2f} to ${nf:,.2f}."))
    return [{"kind": k, "title": t, "body": b} for k, t, b in out]


def due(kind, sent, now=None):
    """True when this kind has not been sent inside the cooldown."""
    now = now or datetime.now(timezone.utc)
    try:
        last = datetime.fromisoformat((sent or {}).get(kind))
    except (TypeError, ValueError):
        return True
    return now - last >= COOLDOWN
