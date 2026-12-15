"""Per-share diagnostics. Relative prices and user assumptions never enter a buy signal."""
from datetime import date

import intrinsic_value as iv

WEIGHTS = {"bear": .25, "base": .50, "bull": .25}


def scenarios(point):
    """All three cases must come from one saved model, including an explicit zero downside."""
    point = point or {}
    cases = {"bear": iv.number(point.get("bear")),
             "base": iv.number(point.get("model_value", point.get("value"))),
             "bull": iv.number(point.get("bull"))}
    if any(v is None or v < 0 for v in cases.values()) or not cases["bear"] <= cases["base"] <= cases["bull"]:
        return None
    return {"cases": cases, "weights": WEIGHTS.copy(),
            "weighted": sum(cases[k] * w for k, w in WEIGHTS.items())}


def verified_forward(ticker, data, estimate, today=None):
    """Provider timestamp is retrieval date. Never infer EPS from the price."""
    if not isinstance(estimate, dict) or not data.get("share_basis_verified") or data.get("missing"):
        return None
    if (estimate.get("symbol") != ticker or estimate.get("currency") != "USD"
            or data.get("currency") != "USD" or not iv.recent(estimate.get("as_of"), today or date.today(), 7)):
        return None
    eps = iv.positive(estimate.get("eps"))
    if eps:
        return {"eps": eps, "as_of": estimate["as_of"], "symbol": ticker, "currency": "USD"}


def earnings_prices(ticker, full, hm, estimate, today=None):
    """Apply one historical multiple to two distinct EPS bases. Neither is intrinsic."""
    full = full or {}
    data = full.get("inputs") or {}
    out = {"history": None, "forward": None}
    if (data.get("missing") or data.get("currency") != "USD" or not data.get("share_basis_verified")
            or not data.get("filed_basis") or not iv.recent(data.get("period_end"), today or date.today(), 180)):
        return dict(out, reason="Needs recent USD filings and a verified share count.")
    pe = next((r for r in (hm or {}).get("rows") or [] if r.get("key") == "pe"), {})
    windows = {w["years"]: w for w in pe.get("windows", []) if w.get("available")
               and iv.positive(w.get("median")) and (w.get("n") or 0) >= 12}
    win = windows.get(5) or windows.get(3) or windows.get(10)
    if not win:
        return dict(out, reason="Needs a comparable multi-year P/E history.")
    multiple = iv.positive(win["median"])
    out.update(multiple=multiple, years=win["years"], months=win["n"])
    eps = iv.positive(data.get("ttm_eps"))
    if eps and not data.get("abnormal_earnings"):
        out["history"] = eps * multiple
        out["eps"] = eps
    forward = verified_forward(ticker, data, estimate, today)
    rate = iv.positive((full.get("capital_cost") or {}).get("cost_of_equity"))
    if forward and rate:
        out.update(forward=forward["eps"] * multiple / (1 + rate),
                   forecast=forward["eps"], fetched=forward["as_of"], rate=rate)
    return out


def segment_price(parts):
    """A partial edit still imports the current stock price into unedited segments."""
    rows = (parts or {}).get("rows") or []
    if not parts or not parts.get("available") or len(rows) < 2 or not all(r.get("edited") for r in rows):
        return None
    return iv.positive(parts.get("per_share"))


def drivers(point, full):
    full = full or {}
    inputs = full.get("inputs") or {}
    s = (full.get("assumptions") or {}).get("base") or {}
    cycle = inputs.get("cycle") or {}
    return {"model": inputs.get("method_label") or point.get("method_label") or point.get("method"),
            "period": inputs.get("period_end"), "version": full.get("version"),
            "growth": iv.number(s.get("growth")), "discount": iv.number(s.get("discount")),
            "margin": iv.number(s.get("margin")), "terminal": iv.number(s.get("terminal")),
            "margin_years": len(cycle.get("years") or []) if cycle.get("operating_quartiles") else 0,
            "scenarios": scenarios(point)}
