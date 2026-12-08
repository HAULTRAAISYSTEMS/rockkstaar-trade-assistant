"""What $1 buys: cents of value, earnings and cash for each dollar you pay.

Two ways to read a price, both in cents per dollar:

  • Price per $1 of fair value — price ÷ the app's fair value. 75¢ means a
    25% discount (the margin of safety); $1.12 means a 12% premium. The
    headline uses the ladder's fair value (the same number the zones, badges
    and alerts use), and each valuation method is shown on its own.
  • Yield per $1 paid — earnings ÷ price (P/E flipped) and free cash flow ÷
    price, next to the 10-year Treasury yield: what a safe dollar earns.

"Cheap" only matters for a business worth owning, so the scanner and the
alerts look at quality (report card grade A or B) together with the discount.
"""
from __future__ import annotations

GAUGE_LO, GAUGE_HI = 50.0, 150.0          # cents shown on the gauge
ALERT_CHOICES = ("off", "90", "80", "75", "70")
ALERT_DEFAULT = "80"
GOOD_GRADES = ("A", "B")


def band(cents: float) -> dict:
    if cents <= 75:
        return {"key": "deep", "label": "Deep discount", "tone": "load"}
    if cents <= 90:
        return {"key": "discount", "label": "Discount", "tone": "accum"}
    if cents <= 110:
        return {"key": "near", "label": "Near fair value", "tone": "fair"}
    return {"key": "premium", "label": "Premium", "tone": "pricey"}


def per_dollar(price: float | None, fair: float | None) -> dict | None:
    """Cents paid for each $1 of fair value."""
    if not isinstance(price, (int, float)) or not isinstance(fair, (int, float)) or price <= 0 or fair <= 0:
        return None
    cents = price / fair * 100
    b = band(cents)
    off = 1 - price / fair
    return {"cents": cents, "cents_fmt": _cents(cents), "fair": fair, "fair_fmt": f"${fair:,.2f}",
            "discount": off, "discount_fmt": (f"{off * 100:.0f}% discount" if off > 0.005 else
                                              f"{-off * 100:.0f}% premium" if off < -0.005 else "at fair value"),
            "gauge": max(0.0, min(100.0, (cents - GAUGE_LO) / (GAUGE_HI - GAUGE_LO) * 100)),
            **{f"band_{k}": v for k, v in b.items()}}


def _cents(c: float) -> str:
    return f"{c:.0f}¢" if c < 99.5 else f"${c / 100:.2f}"


def yields(valuation: dict | None, treasury_pct: float | None = None) -> dict:
    """Cents of yearly earnings and free cash flow per $1 paid."""
    v = valuation or {}
    out = {}
    for key, mult, label in (("earnings", v.get("pe"), "earnings"), ("fcf", v.get("pfcf"), "free cash flow")):
        if isinstance(mult, (int, float)) and mult > 0:
            c = 100.0 / mult
            out[key] = {"cents": c, "fmt": f"{c:.1f}¢" if c < 10 else f"{c:.0f}¢", "label": label, "multiple": mult}
        else:
            out[key] = {"cents": None, "fmt": "—", "label": label,
                        "why": "losing money" if isinstance(mult, (int, float)) and mult <= 0 else "n/a"}
    t = treasury_pct if isinstance(treasury_pct, (int, float)) and 0 < treasury_pct < 25 else None
    out["treasury"] = {"cents": t, "fmt": f"{t:.1f}¢" if t is not None else "—"}
    best = max([x["cents"] for x in (out["earnings"], out["fcf"]) if x["cents"] is not None], default=None)
    if t is None or best is None:
        out["vs_treasury"] = None
    elif best >= t:
        out["vs_treasury"] = f"Each $1 earns more than a 10-year Treasury pays ({best:.1f}¢ vs {t:.1f}¢) — before any growth."
    else:
        out["vs_treasury"] = (f"Each $1 earns less than a 10-year Treasury pays ({best:.1f}¢ vs {t:.1f}¢). "
                              f"Growth has to make up the gap.")
    return out


def card(price: float | None, ladder_fair: float | None, methods: list[dict] | None = None,
         valuation: dict | None = None, treasury_pct: float | None = None) -> dict:
    """The 'What $1 buys' block for a stock page."""
    head = per_dollar(price, ladder_fair)
    rows = []
    for m in methods or []:
        pd = per_dollar(price, m.get("fair")) if m.get("fair") else None
        rows.append({"label": m.get("label"), "counted": bool(m.get("usable")), "pending": bool(m.get("pending")),
                     "cents_fmt": pd["cents_fmt"] if pd else "—", "tone": pd["band_tone"] if pd else None,
                     "fair_fmt": pd["fair_fmt"] if pd else "—"})
    return {"available": bool(head), "head": head, "methods": rows, "yields": yields(valuation, treasury_pct)}


def from_zone(zone: dict | None) -> dict | None:
    """Cents per $1 from a cached value-zone summary (fair = the ladder's
    accumulate top, i.e. its base / usual value)."""
    z = zone or {}
    if not z.get("available"):
        return None
    return per_dollar(z.get("price"), z.get("value") if "value" in z else z.get("accum_top"))


def scan_rows(tickers, zone_for, fund_for, grade_for) -> list[dict]:
    """One row per ticker for the discount scanner, cheapest first.
    zone_for / fund_for read caches only; a ticker not built yet says so."""
    rows = []
    for t in tickers:
        z = zone_for(t)
        pd = from_zone(z)
        data = fund_for(t) or {}
        g = grade_for(t, data) if data else None
        y = yields(data.get("valuation"))
        rows.append({"ticker": t, "name": data.get("company_name") or "", "ready": pd is not None,
                     "cents": pd["cents"] if pd else None, "cents_fmt": pd["cents_fmt"] if pd else "—",
                     "discount_fmt": pd["discount_fmt"] if pd else "", "tone": pd["band_tone"] if pd else None,
                     "band": pd["band_label"] if pd else ("Building…" if z is None else "No fair value"),
                     "price_fmt": f"${z['price']:,.2f}" if pd else "—", "fair_fmt": pd["fair_fmt"] if pd else "—",
                     "zone_label": (z or {}).get("zone_label") or "", "basis": (z or {}).get("basis") or "",
                     "grade": g, "quality": bool(g in GOOD_GRADES),
                     "earn_fmt": y["earnings"]["fmt"], "fcf_fmt": y["fcf"]["fmt"]})
    rows.sort(key=lambda r: (r["cents"] is None, r["cents"] if r["cents"] is not None else 0))
    return rows


def alert_hits(user_threshold: str | None, zones: dict, grades: dict, last: dict) -> tuple[list[str], dict]:
    """Quality names that just crossed under the user's cents-per-dollar line.

    Returns (lines, new_state). State per ticker is 'in' or 'out' so a name
    alerts once when it crosses, not every day it stays cheap.
    """
    thr = (user_threshold or ALERT_DEFAULT).strip()
    state = {}
    if thr == "off" or thr not in ALERT_CHOICES:
        return [], state
    limit = float(thr)
    lines = []
    for t, z in sorted(zones.items()):
        pd = from_zone(z)
        if not pd:
            continue
        inside = pd["cents"] <= limit and grades.get(t) in GOOD_GRADES
        state[t] = "in" if inside else "out"
        if inside and last.get(t) != "in":
            lines.append(f"💲 {t} at {pd['cents_fmt']} per $1 of fair value — grade {grades[t]} "
                         f"(${z['price']:,.2f} vs fair {pd['fair_fmt']})")
    return lines, state
