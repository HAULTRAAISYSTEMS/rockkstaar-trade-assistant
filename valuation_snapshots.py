"""Valuation snapshots: one per earnings report, and why the value changed.

Each time a company reports (a new fiscal period end in its SEC data), the
app's base-case fair value, the bear/bull range, the zone, valuation
confidence and the earnings it rests on are stored once, keyed by that period
end. Comparing two snapshots separates what the *price* did from what the
*value* did, and splits a change in fair value into its two parts:

    fair value = earnings per share × the multiple applied
    Δ fair     = (1 + Δ earnings) × (1 + Δ multiple) − 1

so "fair value fell 12%" reads as "earnings fell 20%, the multiple applied
rose 10%", never as a mystery. When earnings are missing in either snapshot
the split is left out, not guessed.
"""
from __future__ import annotations

from datetime import date

KIND = "valuation"
MAX_ROWS = 24


def _num(x):
    return float(x) if isinstance(x, (int, float)) and not isinstance(x, bool) else None


def _pct(v):
    return "—" if v is None else f"{v:+.0%}"


def _money(v):
    return "—" if v is None else f"${v:,.2f}"


def snapshot(*, period_end: str, price, fair, bear=None, bull=None, zone=None, zone_label=None,
             confidence=None, eps=None, basis="", recorded: str | None = None) -> dict:
    return {"period_end": period_end, "recorded": recorded or date.today().isoformat(),
            "price": _num(price), "fair": _num(fair), "bear": _num(bear), "bull": _num(bull),
            "zone": zone, "zone_label": zone_label, "confidence": confidence, "eps": _num(eps), "basis": basis or ""}


def record(conn, ticker: str, snap: dict) -> bool:
    """Store the snapshot for this earnings period once. True if new."""
    import intel_hub
    if not snap.get("period_end") or not snap.get("fair"):
        return False
    if intel_hub.get_snapshot(conn, ticker, KIND, snap["period_end"]):
        return False
    intel_hub.put_snapshot(conn, ticker, KIND, snap["period_end"], snap,
                           sources=[{"name": "SEC filings via the app's value ladder"}],
                           as_of=snap["period_end"], confidence=snap.get("confidence") or "unknown")
    return True


def load(conn, ticker: str) -> list[dict]:
    import intel_hub
    rows = [s["data"] for s in intel_hub.snapshots(conn, ticker, KIND)]
    return sorted(rows, key=lambda r: r["period_end"])[-MAX_ROWS:]


def explain(prev: dict, cur: dict) -> dict:
    """What changed between two reports: price vs value, and the value split."""
    out = {"from": prev["period_end"], "to": cur["period_end"]}
    p0, p1, f0, f1 = prev.get("price"), cur.get("price"), prev.get("fair"), cur.get("fair")
    out["price_change"] = p1 / p0 - 1 if p0 and p1 else None
    out["fair_change"] = f1 / f0 - 1 if f0 and f1 else None
    e0, e1 = prev.get("eps"), cur.get("eps")
    if f0 and f1 and e0 and e1 and e0 > 0 and e1 > 0:
        m0, m1 = f0 / e0, f1 / e1
        out["eps_change"] = e1 / e0 - 1
        out["multiple_change"] = m1 / m0 - 1
        out["multiple_from"], out["multiple_to"] = m0, m1
    parts = []
    if out["fair_change"] is not None:
        parts.append(f"Fair value {_pct(out['fair_change'])} ({_money(f0)} → {_money(f1)})")
        if out.get("eps_change") is not None:
            parts.append(f"earnings per share {_pct(out['eps_change'])}, multiple applied "
                         f"{_pct(out['multiple_change'])} ({out['multiple_from']:.1f}x → {out['multiple_to']:.1f}x)")
        elif e0 is None or e1 is None:
            parts.append("earnings not recorded for both reports, so the split isn't shown")
        elif e0 <= 0 or e1 <= 0:
            parts.append("a loss in one report, so the earnings/multiple split has no meaning")
    if out["price_change"] is not None:
        parts.append(f"price {_pct(out['price_change'])} ({_money(p0)} → {_money(p1)})")
    if out["fair_change"] is not None and out["price_change"] is not None:
        gap = out["price_change"] - out["fair_change"]
        out["verdict"] = ("Price ran ahead of value" if gap > 0.10 else "Value grew faster than price" if gap < -0.10
                          else "Price and value moved together")
    if prev.get("zone_label") and cur.get("zone_label") and prev["zone_label"] != cur["zone_label"]:
        parts.append(f"zone {prev['zone_label']} → {cur['zone_label']}")
    if prev.get("basis") and cur.get("basis") and prev["basis"] != cur["basis"]:
        parts.append(f"method changed: {prev['basis']} → {cur['basis']}")
    out["text"] = "; ".join(parts) + "." if parts else "Nothing comparable between these reports."
    return out


def _mos(price, fair) -> dict:
    """Margin of safety, or the premium when the price is above fair value."""
    if not price or not fair:
        return {"mos_label": "margin of safety", "mos_fmt": "—"}
    m = 1 - price / fair
    return ({"mos_label": "margin of safety", "mos_fmt": f"{m:.0%}"} if m >= 0
            else {"mos_label": "premium", "mos_fmt": f"{-m:.0%}"})


def build(rows: list[dict]) -> dict:
    """Rows newest first, each with the explanation from the report before it."""
    rows = sorted(rows or [], key=lambda r: r["period_end"])
    out = []
    for i, r in enumerate(rows):
        item = dict(r, fair_fmt=_money(r.get("fair")), price_fmt=_money(r.get("price")),
                    **_mos(r.get("price"), r.get("fair")))
        if i:
            item["change"] = explain(rows[i - 1], r)
        out.append(item)
    out.reverse()
    return {"available": bool(out), "rows": out,
            "note": ("One snapshot per earnings report, kept from the first time the app valued the stock after "
                     "that report; earlier reports aren't reconstructed.")}
