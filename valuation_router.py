"""Which valuation methods fit this business — and which don't.

One corporate DCF does not fit a bank, an ETF or a company that loses money.
This reads the company's profile (industry, maturity, profitability and
financial structure) and assigns every supported method a role:

    primary         the method the headline intrinsic value rests on
    cross-check     an independent intrinsic estimate that should agree
    comparative     a relative measure (multiples, own history) — context only,
                    never presented as intrinsic value
    not applicable  with the reason it would mislead for this business

Methods: multi-stage DCF, reverse DCF, normalised forward earnings, EV/FCF,
residual income, price-to-tangible-book, sum of the parts,
probability-weighted scenarios, ETF underlying-holdings valuation.

Every value comes from the app's filed data or the saved institutional model;
missing inputs are named, never filled. The two stated assumptions (cost of
equity 10%, long-run growth 3%) are shown wherever they are used.
"""
from __future__ import annotations

from statistics import median

import industry_models

COST_OF_EQUITY = 0.10
LONG_RUN_GROWTH = 0.03
SCENARIO_WEIGHTS = {"bear": 0.25, "base": 0.50, "bull": 0.25}
ETF_MIN_COVERAGE = 60.0       # % of the fund's weight that must be valued
ETF_WORDS = ("exchange traded fund", "etf", "exchange-traded")
FINANCIAL_WORDS = ("capital markets", "brokerage", "asset management", "credit services", "investment banking",
                   "financial data", "consumer finance")

METHODS = (
    ("dcf", "Multi-stage discounted cash flow"),
    ("reverse_dcf", "Reverse DCF"),
    ("normalized", "Normalised forward earnings"),
    ("ev_fcf", "EV / free cash flow"),
    ("residual_income", "Residual income"),
    ("ptbv", "Price to tangible book"),
    ("sotp", "Sum of the parts"),
    ("scenarios", "Probability-weighted scenarios"),
    ("etf", "ETF underlying holdings"),
)
ROLE_LABEL = {"primary": "Primary", "cross": "Cross-check", "comparative": "Comparative only",
              "na": "Not applicable"}


def _num(x):
    return float(x) if isinstance(x, (int, float)) and not isinstance(x, bool) and x == x else None


def _money(v):
    if v is None:
        return "—"
    a = abs(v)
    s = "-" if v < 0 else ""
    if a >= 1e9:
        return f"{s}${a / 1e9:,.1f}B"
    if a >= 1e6:
        return f"{s}${a / 1e6:,.0f}M"
    return f"{s}${a:,.2f}"


def _pct(v, d=0):
    return "—" if v is None else f"{v * 100:.{d}f}%"


def _years(fund):
    rows = [r for r in (fund or {}).get("business_history") or [] if r.get("period_end")]
    return sorted(rows, key=lambda r: str(r["period_end"]), reverse=True)


def is_etf(ticker, fund, etf_snapshot=None):
    d = fund or {}
    text = f"{d.get('industry') or ''} {d.get('sector') or ''} {d.get('asset_type') or ''}".lower()
    return bool(etf_snapshot) or any(w in text for w in ETF_WORDS) or d.get("is_etf") is True


def profile(ticker, fund, etf_snapshot=None):
    """Industry kind, maturity, profitability and financial structure."""
    d = fund or {}
    if is_etf(ticker, d, etf_snapshot):
        return {"kind": "etf", "kind_label": "ETF", "maturity": None, "profitable": None, "structure": "fund",
                "why": "An exchange-traded fund: its value is the value of what it holds.",
                "facts": []}
    kind, why = industry_models.classify(ticker, d)
    text = f"{d.get('industry') or ''}".lower()
    if kind not in ("bank", "insurer") and any(w in text for w in FINANCIAL_WORDS):
        kind, why = "financial", "A capital-markets or credit business: its balance sheet is its operating asset."
    years = _years(d)
    y = years[0] if years else {}
    rev, ni = _num(y.get("revenue")), _num(y.get("net_income"))
    cfo, capex = _num(y.get("cfo")), _num(y.get("capex"))
    fcf = cfo - abs(capex) if cfo is not None and capex is not None else None
    prev = _num(years[1].get("revenue")) if len(years) > 1 else None
    growth = rev / prev - 1 if rev and prev and prev > 0 else None
    profitable = None if ni is None and fcf is None else bool((ni or 0) > 0 and (fcf is None or fcf > 0))
    if rev is None:
        maturity = None
    elif rev < 500e6 or (growth is not None and growth > 0.30):
        maturity = "early" if (ni is None or ni <= 0) else "high-growth"
    elif growth is not None and growth > 0.12:
        maturity = "growth"
    else:
        maturity = "mature"
    cap = d.get("capital") or {}
    debt, equity = _num(cap.get("debt")), _num(cap.get("equity"))
    if kind in ("bank", "insurer", "financial"):
        structure = "balance-sheet-funded (deposits, float or client funding)"
    elif equity is not None and equity <= 0:
        structure = "negative book equity"
    elif debt is not None and equity and debt / equity > 2:
        structure = "highly levered"
    else:
        structure = "conventional"
    facts = [f"revenue {_money(rev)}" if rev is not None else "",
             f"growth {_pct(growth)}" if growth is not None else "",
             f"net income {_money(ni)}" if ni is not None else "",
             f"free cash flow {_money(fcf)}" if fcf is not None else ""]
    label = "Financial services" if kind == "financial" else industry_models.KINDS[kind][0]
    return {"kind": kind, "kind_label": label, "maturity": maturity,
            "profitable": profitable, "structure": structure, "why": why, "growth": growth,
            "facts": [f for f in facts if f]}


def roles(p, *, segments=0):
    """{method: (role, reason)} for this profile."""
    k, unprofitable = p["kind"], p.get("profitable") is False
    r = {}
    if k == "etf":
        for key, _ in METHODS:
            r[key] = ("na", "A fund has no operating cash flows of its own; it is valued through its holdings.")
        r["etf"] = ("primary", "Weighted value of the fund's holdings against what they cost through the fund.")
        return r
    fin = k in ("bank", "insurer", "financial")
    r["dcf"] = (("na", "Deposits and float are the raw material, not financing — a corporate DCF misreads a "
                       "financial company's cash flows.") if fin else
                ("cross", "Losses make a single DCF headline unreliable; its bear/base/bull feed the scenario "
                          "weighting instead.") if unprofitable else
                ("primary", "Free cash flow to the firm, forecast in stages and discounted at the cost of capital."))
    r["reverse_dcf"] = (("na", "Not defined for financial companies.") if fin else
                        ("cross", "What growth today's price already assumes — a plausibility check, not a value."))
    r["normalized"] = (("comparative", "Mid-cycle earnings priced at the company's own median P/E — relative, "
                                       "because it rests on a historical multiple.")
                       if k in ("semis", "cyclical") else
                       ("na", "No losses to normalise through.") if unprofitable else
                       ("comparative", "Earnings at the company's own median P/E — relative context only."))
    r["ev_fcf"] = (("na", "Enterprise value isn't meaningful when debt is operating funding.") if fin else
                   ("na", "Free cash flow is negative.") if unprofitable else
                   ("comparative", "Today's EV / free cash flow against the company's own history."))
    r["residual_income"] = (("primary", "Book value plus the returns earned above the cost of equity — the "
                                        "standard intrinsic model for a bank or insurer.") if fin else
                            ("na", "Book value isn't what drives an operating company's value."))
    r["ptbv"] = (("cross" if k in ("insurer", "financial") else "primary",
                  "Justified price to tangible book from return on tangible equity.") if fin else
                 ("na", "Tangible book understates businesses built on intangibles."))
    r["sotp"] = (("cross", f"{segments} reported segments — each valued on its own, at your multiples.")
                 if segments >= 2 else ("na", "Fewer than two reported segments."))
    r["scenarios"] = (("primary", "Unprofitable today: the value is a weighting of how the bear, base and "
                                  "bull paths play out, not one forecast.") if unprofitable else
                      ("na", "Not defined for financial companies.") if fin else
                      ("cross", "Bear 25% / base 50% / bull 25% — tests whether the base case leans optimistic."))
    r["etf"] = ("na", "Not a fund.")
    if k == "reit":
        r["dcf"] = ("primary", "Dividend discount on distributable cash — the model REITs are valued on.")
        r["normalized"] = ("comparative", "Price / FFO against its own history.")
    return r


def _ptbv(fund, price, shares):
    d = fund or {}
    cap = d.get("capital") or {}
    years = _years(d)
    ni = _num(years[0].get("net_income")) if years else None
    equity = _num(cap.get("equity"))
    goodwill, intang = _num(cap.get("goodwill")), _num(cap.get("intangibles"))
    if equity is None or ni is None or not shares:
        return {"value": None, "missing": [m for m, v in (("equity", equity), ("net income", ni), ("shares", shares))
                                           if not v]}
    tangible = equity - (goodwill or 0) - (intang or 0)
    basis = "tangible" if goodwill is not None or intang is not None else "book (goodwill not reported here)"
    if tangible <= 0:
        return {"value": None, "missing": ["positive tangible equity"]}
    rote = ni / tangible
    tbvps = tangible / shares
    r, g = COST_OF_EQUITY, LONG_RUN_GROWTH
    out = {"tbvps": tbvps, "rote": rote, "basis": basis,
           "inputs": [f"{basis} equity {_money(tangible)}", f"return on it {_pct(rote, 1)}",
                      f"cost of equity {_pct(r)} (stated assumption)", f"long-run growth {_pct(g)} (stated assumption)"],
           "formula": "tangible book per share × (ROTE − g) ÷ (r − g)"}
    if rote <= g:
        return {**out, "value": None, "missing": ["return on tangible equity above long-run growth"]}
    out["multiple"] = (rote - g) / (r - g)
    out["value"] = tbvps * out["multiple"]
    if price:
        out["inputs"].append(f"price / tangible book today {price / tbvps:.2f}x")
    return out


def _scenario_value(point):
    vals = {k: _num((point or {}).get(k)) for k in ("bear", "bull")}
    vals["base"] = _num((point or {}).get("value"))
    if any(v is None for v in vals.values()):
        return None
    return sum(vals[k] * w for k, w in SCENARIO_WEIGHTS.items())


def _reverse(point_full, price):
    try:
        import intrinsic_value as iv
        if not point_full or not price:
            return None
        data = point_full.get("inputs") or {}
        base = (point_full.get("assumptions") or {}).get("base")
        return iv.reverse(price, data, base) if data and base else None
    except Exception:
        return None


def _etf(snapshot, holdings_points):
    """Holdings-weighted price per $1 of estimated value, Moderate+ confidence only."""
    if not snapshot:
        return {"value": None, "missing": ["a dated holdings file for this fund"]}
    covered = weight = 0.0
    paid = 0.0
    used = []
    for c in snapshot.get("constituents") or []:
        p = (holdings_points or {}).get(c["ticker"]) or {}
        v, px = _num(p.get("value")), _num(p.get("price"))
        level = (p.get("confidence") or {}).get("level")
        weight += c["weight_pct"]
        if v and px and v > 0 and level in ("medium", "high"):
            covered += c["weight_pct"]
            paid += c["weight_pct"] * px / v
            used.append(c["ticker"])
    out = {"as_of": snapshot.get("as_of"), "source": snapshot.get("source"), "coverage": covered,
           "holdings": len(snapshot.get("constituents") or []), "valued": used}
    if covered < ETF_MIN_COVERAGE:
        return {**out, "value": None,
                "missing": [f"valued holdings covering at least {ETF_MIN_COVERAGE:.0f}% of the fund "
                            f"(have {covered:.0f}%)"]}
    out["cents"] = paid / covered * 100
    return out


def build(ticker, fund, *, price=None, point=None, point_full=None, hm=None, im=None, segments=0,
          etf_snapshot=None, holdings_points=None):
    """Method table for the Thesis & Valuation page. Never raises."""
    try:
        p = profile(ticker, fund, etf_snapshot)
        role = roles(p, segments=segments)
        price = _num(price) or _num((point or {}).get("price"))
        method = (point or {}).get("method")
        conf = ((point or {}).get("confidence") or {}).get("level")
        shares = _num(((point_full or {}).get("inputs") or {}).get("shares")) or \
            _num(((fund or {}).get("business_ttm") or {}).get("diluted_shares"))
        rows = []
        for key, label in METHODS:
            rl, reason = role[key]
            row = {"key": key, "label": label, "role": rl, "role_label": ROLE_LABEL[rl], "reason": reason,
                   "value": None, "value_fmt": "—", "note": "", "inspect": None}
            if rl == "na":
                rows.append(row)
                continue
            if key == "dcf" and method in ("fcff", "ddm") and point:
                row["value"] = _num(point.get("value"))
                row["note"] = f"{point.get('method_label') or method} · {('Moderate' if conf == 'medium' else (conf or 'unknown').capitalize())} confidence"
            elif key == "residual_income" and method == "residual_income" and point:
                row["value"] = _num(point.get("value"))
                row["note"] = point.get("method_label") or "Residual income"
            elif key == "reverse_dcf":
                g = _reverse(point_full, price)
                row["value_fmt"] = f"{g:.1%} a year implied" if g is not None else "—"
                row["note"] = ("Starting growth today's price requires, with the model's margins and discount rate."
                               if g is not None else "Needs a saved cash-flow model and a current quote.")
                rows.append(row)
                continue
            elif key == "ptbv":
                pt = _ptbv(fund, price, shares)
                row["value"] = pt.get("value")
                row["note"] = (f"{pt['multiple']:.2f}x tangible book of ${pt['tbvps']:.2f}" if pt.get("value")
                               else "Missing: " + "; ".join(pt.get("missing") or []))
                if pt.get("inputs"):
                    row["inspect"] = {"title": label, "formula": pt.get("formula"), "inputs": pt["inputs"],
                                      "source": "SEC balance sheet and income statement",
                                      "limits": "Very sensitive to the cost of equity. Unbooked loan losses are not in book value."}
            elif key == "scenarios":
                v = _scenario_value(point)
                row["value"] = v
                row["note"] = ("Bear 25% · base 50% · bull 25% of the saved model's cases" if v is not None
                               else "Needs the saved model's bear, base and bull values.")
            elif key == "normalized":
                if im and im.get("available") and im.get("kind") in ("semis", "cyclical", "utility", "reit"):
                    row["value_fmt"] = im.get("fair_fmt") or "—"
                    row["note"] = "Relative: own median multiple — not intrinsic value."
                else:
                    pe = next((r for r in (hm or {}).get("rows") or [] if r.get("key") == "pe"), None)
                    row["value_fmt"] = (pe or {}).get("today_fmt") or "—"
                    row["note"] = "P/E today vs its own history — relative context, not intrinsic value."
                rows.append(row)
                continue
            elif key == "ev_fcf":
                fy = next((r for r in (hm or {}).get("rows") or [] if r.get("key") == "pfcf"), None)
                row["value_fmt"] = (fy or {}).get("today_fmt") or "—"
                win = [w for w in (fy or {}).get("windows") or [] if w.get("available")]
                row["note"] = (f"vs {win[0].get('median_fmt')} median over its own history" if win
                               else "Own-history comparison needs a year of monthly prices.")
                rows.append(row)
                continue
            elif key == "sotp":
                row["note"] = "Segment values at your multiples — in the Sum of the parts card."
                rows.append(row)
                continue
            elif key == "etf":
                e = _etf(etf_snapshot, holdings_points)
                if e.get("cents") is not None:
                    row["value_fmt"] = f"{e['cents']:.0f}¢ per $1 of underlying value"
                    row["note"] = (f"{e['coverage']:.0f}% of the fund's weight valued ({len(e['valued'])} of "
                                   f"{e['holdings']} holdings) · holdings as of {e['as_of']}")
                else:
                    row["note"] = "Missing: " + "; ".join(e.get("missing") or [])
                row["etf"] = e
                rows.append(row)
                continue
            if row["value"] is not None:
                row["value_fmt"] = _money(row["value"])
                if price:
                    row["vs_price_fmt"] = f"{row['value'] / price - 1:+.0%} vs price"
            elif not row["note"]:
                row["note"] = "No value: the saved model doesn't support this method yet."
            rows.append(row)
        intrinsic = [r for r in rows if r["role"] in ("primary", "cross") and r["value"]]
        spread = None
        if len(intrinsic) >= 2:
            vals = [r["value"] for r in intrinsic]
            spread = max(vals) / min(vals) - 1 if min(vals) > 0 else None
        return {"available": True, "ticker": ticker, "profile": p, "rows": rows,
                "primary": [r["label"] for r in rows if r["role"] == "primary"],
                "spread": spread, "spread_fmt": _pct(spread) if spread is not None else None,
                "divergent": spread is not None and spread > 0.5,
                "assumptions": [f"cost of equity {_pct(COST_OF_EQUITY)} and long-run growth "
                                f"{_pct(LONG_RUN_GROWTH)} where book-value methods use them (stated assumptions)"]}
    except Exception as exc:  # never break the page
        return {"available": False, "ticker": ticker, "error": str(exc)[:200], "rows": []}
