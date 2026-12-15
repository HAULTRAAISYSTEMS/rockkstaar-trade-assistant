"""Sum of the parts: reported segments plus probability-weighted options.

Reported segments come from the company's own annual report (filing_segments:
revenue by segment, only when the members add up to reported revenue). Each is
valued at an EV / sales multiple. The starting multiple for every segment is the
company's own EV / sales today, so before anything is edited the parts add up to
the market's enterprise value; the user changes the multiple segment by segment.
No peer multiple is invented.

Speculative businesses that have no reported revenue yet (for Tesla: FSD,
Robotaxi, Optimus) are entered by the user: value if it works, probability it
works, and years until it does. Each counts as value × probability, discounted
back. Nothing is pre-filled with a number.

The useful output is the gap: what the market's enterprise value implies for
everything that is not a reported segment — the premium it is already paying
for the options.
"""
from __future__ import annotations

import json

MAX_OPTIONS = 8
DEFAULT_DISCOUNT = 0.10
SUGGESTED_OPTIONS = {"TSLA": ["Full Self-Driving (FSD)", "Robotaxi", "Optimus"]}
# Other companies' businesses, or ones with no confirmed economics, are never credited to the company.
EXCLUDED_VALUE = {"TSLA": {
    "spacex": "SpaceX is a separate company. Review any filed equity stake separately.",
    "space x": "SpaceX is a separate company, not part of Tesla's value.",
    "xai": "xAI is a separate company, not part of Tesla's value.",
    "x.ai": "xAI is a separate company, not part of Tesla's value.",
    "terafab": "TERAFAB has no confirmed economics, so no value is assigned to it.",
}}
BUSINESS_COVERAGE = {"TSLA": {
    "Automotive": "Established. Use reported automotive figures.",
    "Energy storage": "Established. Filed within energy generation and storage.",
    "Charging": "Established. Reported within services and other. Standalone cash flow is unavailable.",
    "FSD": "Existing activity is included in reported automotive figures. Only incremental future cash flows belong in an option.",
    "Robotaxi": "Model separately as an uncertain incremental opportunity. Exclude revenue or assets already in automotive.",
    "Optimus": "Model separately as an uncertain opportunity with assumptions for commercialization and investment.",
}}



def _num(x):
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    return v if v == v and abs(v) != float("inf") else None


def _money(v):
    if v is None:
        return "—"
    a = abs(v)
    s = "-" if v < 0 else ""
    if a >= 1e12:
        return f"{s}${a / 1e12:,.2f}T"
    if a >= 1e9:
        return f"{s}${a / 1e9:,.1f}B"
    if a >= 1e6:
        return f"{s}${a / 1e6:,.0f}M"
    return f"{s}${a:,.2f}"


def excluded_reason(ticker, name):
    """Why an option may not be counted toward this company, or None."""
    text = " ".join(str(name or "").casefold().split())
    for word, why in (EXCLUDED_VALUE.get(str(ticker or "").upper()) or {}).items():
        if word in text:
            return why
    return None


def clean_settings(raw, ticker=None) -> tuple[dict, list[str]]:
    """Validated user inputs: {multiples: {segment: x}, options: [...], discount}."""
    notes = []
    raw = raw if isinstance(raw, dict) else {}
    mult = {}
    for k, v in (raw.get("multiples") or {}).items():
        x = _num(v)
        if x is None:
            continue
        if not 0 <= x <= 100:
            notes.append(f"{k}: EV/sales must be between 0 and 100x.")
            continue
        mult[str(k)[:120]] = x
    disc = _num(raw.get("discount"))
    if disc is None:
        disc = DEFAULT_DISCOUNT
    elif disc > 1:
        disc /= 100
    if not 0.03 <= disc <= 0.30:
        notes.append("Discount rate kept at 10% (allowed 3%–30%).")
        disc = DEFAULT_DISCOUNT
    opts = []
    for o in (raw.get("options") or [])[:MAX_OPTIONS]:
        if not isinstance(o, dict):
            continue
        name = str(o.get("name") or "").strip()[:80]
        if not name:
            continue
        val = _num(o.get("value_b"))
        prob = _num(o.get("probability"))
        yrs = _num(o.get("years"))
        if prob is not None and prob > 1:
            prob /= 100
        if val is not None and val < 0:
            notes.append(f"{name}: value can't be negative."); val = None
        if prob is not None and not 0 <= prob <= 1:
            notes.append(f"{name}: probability must be 0–100%."); prob = None
        if yrs is not None and not 0 <= yrs <= 30:
            notes.append(f"{name}: years must be 0–30."); yrs = None
        why = excluded_reason(ticker, name)
        if why:
            notes.append(f"{name}: {why}")
            continue
        key = " ".join(name.casefold().split())
        if key in {" ".join(item["name"].casefold().split()) for item in opts}:
            notes.append(f"{name}: duplicate option.")
            continue
        opts.append({"name": name, "value_b": val, "probability": prob, "years": yrs if yrs is not None else 5.0})
    return {"multiples": mult, "options": opts, "discount": disc}, notes


def capital_basis(inputs, fund):
    """Same operating-to-equity adjustments for the segment editor and comparison."""
    if inputs:
        if not inputs.get("share_basis_verified") or inputs.get("missing"):
            return dict(shares=None, cash=None, debt=None)
        cash, debt = _num(inputs.get("cash")), _num(inputs.get("debt"))
        return dict(shares=inputs.get("shares"),
                    cash=cash + (inputs.get("bridge_investments") or 0) if cash is not None else None,
                    debt=debt + (inputs.get("finance_lease_debt") or 0) + (inputs.get("minority_claims") or 0)
                    if debt is not None else None)
    cap = fund.get("capital") or {}
    return dict(shares=(fund.get("shares_outstanding") or {}).get("value")
                or (fund.get("business_ttm") or {}).get("diluted_shares"), cash=cap.get("cash"), debt=cap.get("debt"))


def _segment_axis(segments: dict | None):
    for axis in ("Segments", "Products & services"):
        for a in (segments or {}).get("axes") or []:
            if a.get("axis") == axis and a.get("years"):
                return axis, a["years"][0]
    return None, None


def build(*, ticker: str, segments: dict | None, price, shares, cash, debt, settings=None) -> dict:
    t = (ticker or "").upper()
    s, notes = clean_settings(settings, t)
    price, shares, cash, debt = _num(price), _num(shares), _num(cash), _num(debt)
    missing = [label for label, value in (("price", price), ("shares", shares),
                                              ("cash", cash), ("debt", debt))
               if value is None or value < 0 or (label in ("price", "shares") and value == 0)]
    axis, year = _segment_axis(segments)
    seg_note = (segments or {}).get("note") or ""
    base = {"ticker": t, "settings": s, "notes": notes, "segments_note": seg_note,
            "source": (segments or {}).get("source"), "filed": (segments or {}).get("filed"),
            "form": (segments or {}).get("form"), "pending": bool((segments or {}).get("pending")),
            "suggested": SUGGESTED_OPTIONS.get(t, []), "business_coverage": BUSINESS_COVERAGE.get(t, {})}
    if missing or not year:
        return {**base, "available": False,
                "missing": missing + ([] if year else ["a segment breakdown in the annual report that adds up to revenue"])}
    mcap = price * shares
    ev = mcap + debt - cash
    total_rev = year["total"]
    ev_sales = ev / total_rev if total_rev > 0 else None
    rows = []
    reported = 0.0
    for m in year["members"]:
        x = s["multiples"].get(m["name"])
        edited = x is not None
        if x is None:
            x = ev_sales if ev_sales and ev_sales > 0 else None
        val = m["value"] * x if x is not None else None
        if val is not None:
            reported += val
        rows.append({"name": m["name"], "revenue": m["value"], "revenue_fmt": _money(m["value"]),
                     "share_fmt": f"{m['share']:.0%}", "yoy_fmt": f"{m['yoy']:+.0%}" if m.get("yoy") is not None else "—",
                     "multiple": x, "multiple_fmt": f"{x:.2f}x" if x is not None else "—", "edited": edited, "value": val, "value_fmt": _money(val),
                     "inspect": {"title": f"{m['name']} — segment value", "formula": "segment revenue × EV/sales",
                                 "inputs": [f"revenue {_money(m['value'])} (FY ending {year['period_end']})",
                                            (f"EV/sales {x:.2f}x" if x is not None else "EV/sales unavailable") + (" (your input)" if edited else " (company's own EV/sales today)")],
                                 "source": f"SEC {base['form'] or 'annual report'} filed {base['filed'] or '—'}",
                                 "limits": "Revenue only: segment profitability differs and a sales multiple ignores it."}})
    opts = []
    spec = 0.0
    for o in s["options"]:
        if o["value_b"] is None or o["probability"] is None:
            opts.append({**o, "pv": None, "pv_fmt": "Enter value and probability"})
            continue
        pv = o["value_b"] * 1e9 * o["probability"] / (1 + s["discount"]) ** o["years"]
        spec += pv
        opts.append({**o, "pv": pv, "pv_fmt": _money(pv), "value_fmt": _money(o["value_b"] * 1e9),
                     "prob_fmt": f"{o['probability']:.0%}",
                     "inspect": {"title": f"{o['name']} — probability-weighted value",
                                 "formula": "value if it works × probability ÷ (1 + discount)^years",
                                 "inputs": [f"{_money(o['value_b'] * 1e9)} × {o['probability']:.0%} ÷ "
                                            f"{1 + s['discount']:.2f}^{o['years']:g}"],
                                 "source": "Your assumptions", "limits": "Not a filed figure — entirely your estimate."}})
    # Options are shown individually. Different outcomes may use the same
    # assets or cash flows, and neither consolidated filings nor the users'
    # input fields establish independence or a joint probability.
    segment_coverage = all(row["value"] is not None for row in rows)
    total_ev = reported if segment_coverage else None
    per_share = (total_ev - debt + cash) / shares if total_ev is not None else None
    implied_options = (ev - total_ev) if total_ev is not None else None
    return {**base, "available": True, "axis": axis, "period_end": year["period_end"],
            "rows": rows, "options": opts,
            "reported": reported, "reported_fmt": _money(reported), "spec": spec, "spec_fmt": _money(spec),
            "ev": ev, "ev_fmt": _money(ev), "ev_sales": ev_sales, "ev_sales_fmt": f"{ev_sales:.2f}x" if ev_sales else "—",
            "cash_fmt": _money(cash), "debt_fmt": _money(debt),
            "total_fmt": _money(total_ev), "per_share": per_share, "per_share_fmt": _money(per_share),
            "vs_price_fmt": f"{per_share / price - 1:+.0%}" if per_share is not None else "—",
            "implied_options": implied_options, "implied_options_fmt": _money(implied_options),
            "implied_share": implied_options / ev if ev > 0 and implied_options is not None else None,
            "edited": any(r["edited"] for r in rows),
            "inspect_total": {"title": "Sum-of-the-parts value per share",
                              "formula": "(Σ reported segments − debt + cash) ÷ shares",
                              "inputs": [f"reported segments {_money(reported)}",
                                         f"debt {_money(debt)}", f"cash {_money(cash)}", f"shares {shares:,.0f}"],
                              "source": "SEC annual report segments and your multiples",
                              "limits": "Until you change a multiple, reported segments add up to today's EV by construction."},
            "inspect_implied": {"title": "What the market pays beyond the reported segments",
                                "formula": "today's enterprise value − Σ reported segments at your multiples",
                                "inputs": [f"EV {_money(ev)}", f"reported segments {_money(reported)}"],
                                "source": "Live quote, SEC balance sheet and segments",
                                "limits": "Zero until you set segment multiples you believe; then it is the premium priced in for everything else."}}


def dumps(settings: dict) -> str:
    return json.dumps(settings, separators=(",", ":"))
