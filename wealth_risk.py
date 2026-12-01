"""Risk Center: how concentrated, how correlated, how volatile, and what a
bad year would cost — for today's holdings.

Pure calculations (numpy). The route supplies holdings (value, sector),
cash, daily price history and the Millionaire Roadmap plan. Measured numbers
(volatility, beta, correlation, drawdown) come from each holding's own daily
history over the last ~3 years; scenario losses are stated assumptions, shown
with the page, never forecasts.
"""
from __future__ import annotations

import math
from datetime import date, timedelta

import numpy as np

import wealth_outlook as outlook

# Sector fund symbol (globe_sectors map) → readable sector name.
SECTOR_NAMES = {
    "XLK": "Technology", "SMH": "Semiconductors", "XLF": "Financials", "XLY": "Consumer discretionary",
    "XLV": "Health care", "XLI": "Industrials", "XLC": "Communication", "XLE": "Energy",
    "XLU": "Utilities", "XLB": "Materials", "XLRE": "Real estate", "XLP": "Consumer staples",
    "IWM": "Small caps", "INDEX": "Funds & Indexes", "FUT": "Futures & Macro",
}
BROAD_FUNDS = {"SPY", "VOO", "IVV", "VTI", "QQQ", "QQQM", "SCHB", "SCHX", "SCHD", "DIA", "VT", "VXUS",
               "IWM", "RSP", "SPLG", "ITOT", "VUG", "SCHG", "VGT", "XLK", "SMH", "SOXX"}

# Single-holding and grouping thresholds (share of the whole portfolio).
SINGLE_WARN, SINGLE_HIGH = 0.20, 0.35
TOP3_WARN = 0.60
SECTOR_WARN = 0.40

# Hypothetical scenarios: the assumed drop for each sector (negative = loss).
# Unknown sectors take beta × the scenario's market move. Illustrative, not forecasts.
SCENARIOS = [
    {"key": "recession", "name": "Recession", "market": -0.30,
     "why": "Earnings fall across the economy; cyclical sectors fall hardest, staples and utilities least.",
     "sectors": {"Technology": -0.32, "Semiconductors": -0.40, "Financials": -0.38, "Consumer discretionary": -0.38,
                 "Health care": -0.15, "Industrials": -0.35, "Communication": -0.30, "Energy": -0.35,
                 "Utilities": -0.12, "Materials": -0.35, "Real estate": -0.30, "Consumer staples": -0.12,
                 "Small caps": -0.38}},
    {"key": "tech_crash", "name": "Technology crash", "market": -0.20,
     "why": "Tech valuations reset; chip and internet names fall most, defensive sectors hold up.",
     "sectors": {"Technology": -0.40, "Semiconductors": -0.50, "Communication": -0.35, "Consumer discretionary": -0.25,
                 "Health care": -0.08, "Utilities": -0.05, "Consumer staples": -0.05, "Energy": -0.10,
                 "Financials": -0.15, "Industrials": -0.15, "Materials": -0.12, "Real estate": -0.12, "Small caps": -0.22}},
    {"key": "semis", "name": "Semiconductor downturn", "market": -0.08,
     "why": "A chip inventory bust; semis fall hard, the rest of tech some, the wider market a little.",
     "sectors": {"Semiconductors": -0.45, "Technology": -0.15, "Industrials": -0.06, "Communication": -0.06}},
    {"key": "rates", "name": "Rates up 2 points", "market": -0.12,
     "why": "Higher yields cut what future growth is worth today; long-duration growth and real estate fall most, banks gain a little.",
     "sectors": {"Technology": -0.18, "Semiconductors": -0.20, "Communication": -0.15, "Consumer discretionary": -0.15,
                 "Real estate": -0.20, "Utilities": -0.15, "Financials": 0.02, "Energy": 0.0, "Health care": -0.08,
                 "Consumer staples": -0.08, "Industrials": -0.10, "Materials": -0.08, "Small caps": -0.16}},
    {"key": "inflation", "name": "Inflation comes back", "market": -0.15,
     "why": "Prices re-accelerate and the Fed tightens again; energy and materials hold, growth sectors fall.",
     "sectors": {"Energy": 0.10, "Materials": 0.02, "Financials": -0.05, "Technology": -0.20, "Semiconductors": -0.22,
                 "Communication": -0.15, "Consumer discretionary": -0.18, "Real estate": -0.18, "Utilities": -0.12,
                 "Health care": -0.08, "Consumer staples": -0.08, "Industrials": -0.10, "Small caps": -0.18}},
    {"key": "geopolitical", "name": "Geopolitical shock", "market": -0.12,
     "why": "A conflict disrupts trade and chip supply chains; energy spikes, semis and global tech fall.",
     "sectors": {"Semiconductors": -0.25, "Technology": -0.15, "Energy": 0.08, "Industrials": -0.08,
                 "Utilities": -0.05, "Consumer staples": -0.05, "Health care": -0.06}},
]
DECLINES = [-0.10, -0.20, -0.30, -0.50]
DEFAULT_RECOVERY_PCT = 10.0     # market-average recovery assumption, adjustable on the page


def sector_name(code: str | None, ticker: str) -> str:
    if ticker in BROAD_FUNDS and ticker not in SECTOR_NAMES:
        return "Broad market funds"
    if not code:
        return "Unclassified"
    return SECTOR_NAMES.get(code, code)


# ── measured risk ──────────────────────────────────────────────────────────
def _aligned_returns(bars_by_ticker: dict, tickers: list[str], days: int = 756):
    series = {t: outlook._series(bars_by_ticker.get(t)) for t in tickers}
    have = [t for t in tickers if len(series[t]) > 60]
    if not have:
        return [], None, []
    common = sorted(set.intersection(*[set(series[t]) for t in have]))[-days:]
    if len(common) < 60:
        return have, None, common
    mat = np.array([outlook._returns(series[t], common) for t in have])
    return have, mat, common


def measured(holdings: list[dict], cash: float, bars_by_ticker: dict, market_bars) -> dict:
    """Volatility, beta, correlation, drawdown and risk contribution of today's mix."""
    total = sum(h["value"] for h in holdings) + max(0.0, cash or 0)
    tickers = [h["ticker"] for h in holdings]
    per = {t: outlook.stats(bars_by_ticker.get(t), market_bars) for t in tickers}
    w_all = {h["ticker"]: h["value"] / total for h in holdings} if total else {}
    betas = {t: per[t]["beta"] for t in tickers}
    known_beta = [(w_all[t], b) for t, b in betas.items() if b is not None]
    covered = sum(w for w, _ in known_beta)
    beta = sum(w * b for w, b in known_beta) / covered * (1 - (cash or 0) / total) if covered and total else None

    have, mat, common = _aligned_returns(bars_by_ticker, tickers)
    out = {"beta": round(beta, 2) if beta is not None else None, "volatility": None, "max_drawdown": None,
           "drawdown_window": None, "correlation": None, "avg_correlation": None, "risk_contribution": [],
           "history_days": len(common), "per_holding": {}}
    for t in tickers:
        st = per[t]
        out["per_holding"][t] = {"vol": round(st["vol"], 4) if st["vol"] is not None else None,
                                 "beta": round(st["beta"], 2) if st["beta"] is not None else None,
                                 "years": st["years"]}
    if mat is None or not total:
        return out
    w = np.array([w_all[t] for t in have])
    cov = np.cov(mat, ddof=1) * 252 if len(have) > 1 else np.array([[np.var(mat[0], ddof=1) * 252]])
    var = float(w @ cov @ w)
    out["volatility"] = round(math.sqrt(var), 4) if var > 0 else None
    # Risk contribution: each holding's share of the portfolio's variance.
    if var > 0:
        mc = cov @ w
        out["risk_contribution"] = sorted(
            [{"ticker": t, "weight": round(float(w[i]), 4), "risk_share": round(float(w[i] * mc[i] / var), 4)}
             for i, t in enumerate(have)], key=lambda r: -r["risk_share"])
    # Drawdown of today's mix replayed over the shared history (cash held flat).
    daily = (w @ np.expm1(mat)) if len(have) > 1 else w[0] * np.expm1(mat[0])
    level, peak, worst, peak_i, worst_span = 1.0, 1.0, 0.0, 0, (0, 0)
    for i, r in enumerate(daily):
        level *= 1 + float(r)
        if level > peak:
            peak, peak_i = level, i
        dd = level / peak - 1
        if dd < worst:
            worst, worst_span = dd, (peak_i, i)
    out["max_drawdown"] = round(worst, 4)
    if worst < 0:
        day = lambda n: (date(1970, 1, 1) + timedelta(days=int(n))).isoformat()  # noqa: E731
        # returns[i] is the move from common[i] to common[i + 1]
        out["drawdown_window"] = [day(common[worst_span[0] + 1]) if worst_span[0] > 0 else day(common[0]),
                                  day(common[min(worst_span[1] + 1, len(common) - 1)])]
    if len(have) > 1:
        corr = np.corrcoef(mat)
        top = sorted(range(len(have)), key=lambda i: -w[i])[:12]
        out["correlation"] = {"tickers": [have[i] for i in top],
                              "matrix": [[round(float(corr[i, j]), 2) for j in top] for i in top]}
        iu = np.triu_indices(len(have), 1)
        pair_w = np.outer(w, w)[iu]
        out["avg_correlation"] = round(float(np.average(corr[iu], weights=pair_w)), 2) if pair_w.sum() else None
    return out


# ── concentration and exposure ─────────────────────────────────────────────
def concentration(holdings: list[dict], cash: float) -> dict:
    total = sum(h["value"] for h in holdings) + max(0.0, cash or 0)
    if not total:
        return {"total": 0, "rows": [], "flags": []}
    rows = sorted(({"ticker": h["ticker"], "value": round(h["value"], 2), "weight": h["value"] / total,
                    "sector": h["sector"]} for h in holdings), key=lambda r: -r["weight"])
    weights = [r["weight"] for r in rows]
    hhi = sum(x * x for x in weights)
    top3 = sum(weights[:3])
    sectors: dict[str, float] = {}
    for r in rows:
        sectors[r["sector"]] = sectors.get(r["sector"], 0.0) + r["weight"]
    cash_w = max(0.0, cash or 0) / total
    flags = []
    for r in rows:
        if r["weight"] >= SINGLE_HIGH:
            flags.append({"level": "high", "text": f"{r['ticker']} is {r['weight']:.0%} of the portfolio."})
        elif r["weight"] >= SINGLE_WARN:
            flags.append({"level": "warn", "text": f"{r['ticker']} is {r['weight']:.0%} of the portfolio."})
    if top3 >= TOP3_WARN and len(rows) > 3:
        flags.append({"level": "warn", "text": f"Your top three holdings are {top3:.0%} of the portfolio."})
    for name, wt in sectors.items():
        if wt >= SECTOR_WARN and name not in ("Broad market funds", "Unclassified"):
            flags.append({"level": "warn", "text": f"{name} is {wt:.0%} of the portfolio."})
    for r in rows:
        r["weight"] = round(r["weight"], 4)
    return {"total": round(total, 2), "rows": rows, "top1": round(weights[0], 4) if weights else 0,
            "top3": round(top3, 4), "hhi": round(hhi, 4),
            "effective_holdings": round(1 / hhi, 1) if hhi else None,
            "sectors": sorted(({"name": k, "weight": round(v, 4)} for k, v in sectors.items()), key=lambda s: -s["weight"]),
            "cash": round(max(0.0, cash or 0), 2), "cash_weight": round(cash_w, 4), "flags": flags}


def overlap(holdings: list[dict], snapshots: dict, total: float) -> dict:
    """Stocks you own directly AND inside your funds (from fund holdings snapshots)."""
    if not snapshots or not total:
        return {"available": False, "rows": [], "funds": []}
    direct = {h["ticker"]: h["value"] for h in holdings}
    via: dict[str, float] = {}
    for fund, snap in snapshots.items():
        fv = direct.get(fund) or 0
        for c in snap.get("constituents") or []:
            via[c["ticker"]] = via.get(c["ticker"], 0.0) + fv * c["weight_pct"] / 100
    rows = []
    for t, v in via.items():
        d = direct.get(t, 0.0)
        if d and v:
            rows.append({"ticker": t, "direct": round(d / total, 4), "via_funds": round(v / total, 4),
                         "combined": round((d + v) / total, 4)})
    return {"available": True, "rows": sorted(rows, key=lambda r: -r["combined"])[:15],
            "funds": [{"ticker": f, "as_of": s.get("as_of"), "source": s.get("source")} for f, s in snapshots.items()]}


# ── stress tests ──────────────────────────────────────────────────────────
def _holding_drop(h: dict, sc: dict, beta: float | None) -> tuple[float, str]:
    sector = h["sector"]
    if sector in sc["sectors"]:
        return sc["sectors"][sector], "sector"
    b = 1.0 if beta is None or sector == "Broad market funds" else max(0.3, min(2.5, beta))
    return max(-0.95, min(0.5, b * sc["market"])), "beta"


def recovery_months(loss_pct: float, monthly_contrib: float, value_after: float, value_before: float,
                    annual_return_pct: float) -> int | None:
    """Months until the balance is back where it was, at the stated return, with contributions."""
    if value_after >= value_before:
        return 0
    r = (1 + annual_return_pct / 100) ** (1 / 12) - 1
    bal = value_after
    for m in range(1, 12 * 40 + 1):
        bal = bal * (1 + r) + monthly_contrib
        if bal >= value_before:
            return m
    return None


def stress(holdings: list[dict], cash: float, betas: dict, *, plan: dict | None, today: date,
           recovery_pct: float = DEFAULT_RECOVERY_PCT, historical: list | None = None) -> list[dict]:
    """Loss for each scenario and decline, its recovery time and its effect on the Roadmap date."""
    import wealth_roadmap as roadmap
    invested = sum(h["value"] for h in holdings)
    total = invested + max(0.0, cash or 0)
    if not total:
        return []
    monthly = (plan or {}).get("annual_contribution", 0) / 12 if plan else 0.0
    base_date = None
    if plan:
        base_date = roadmap.forecast(plan, total, today, recovery_pct)["goal_date"]

    def roadmap_effect(after):
        if not plan:
            return None
        hit = roadmap.forecast(plan, after, today, recovery_pct)["goal_date"]
        delay = None
        if base_date and hit:
            a, b = date.fromisoformat(base_date), date.fromisoformat(hit)
            delay = (b.year - a.year) * 12 + (b.month - a.month)
        return {"goal_date": hit, "base_goal_date": base_date, "delay_months": delay}

    def finish(row, loss_value):
        after = total + loss_value
        lp = loss_value / total
        row.update(loss=round(loss_value, 2), loss_pct=round(lp, 4), value_after=round(after, 2),
                   recovery_months=recovery_months(lp, monthly, after, total, recovery_pct),
                   recovery_months_no_contrib=recovery_months(lp, 0.0, after, total, recovery_pct),
                   roadmap=roadmap_effect(after))
        return row

    out = []
    for d in DECLINES:
        loss = 0.0
        for h in holdings:
            b = betas.get(h["ticker"])
            b = 1.0 if b is None or h["sector"] == "Broad market funds" else max(0.3, min(2.5, b))
            loss += h["value"] * max(-0.95, b * d)
        out.append(finish({"key": f"decline_{int(-d * 100)}", "kind": "decline", "name": f"Market falls {int(-d * 100)}%",
                           "why": "Each holding moves by its measured beta × the market's fall; cash holds its value.",
                           "market": d}, loss))
    for sc in SCENARIOS:
        loss, rows = 0.0, []
        for h in holdings:
            drop, basis = _holding_drop(h, sc, betas.get(h["ticker"]))
            loss += h["value"] * drop
            rows.append({"ticker": h["ticker"], "drop": round(drop, 4), "basis": basis})
        out.append(finish({"key": sc["key"], "kind": "scenario", "name": sc["name"], "why": sc["why"],
                           "market": sc["market"], "holdings": rows}, loss))
    for sc in historical or []:
        out.append(finish({"key": sc["key"], "kind": "history", "name": sc["name"],
                           "why": f"Replays the real drop of each holding (or beta × the market's {sc['market']:.0%} where its history is too short).",
                           "market": sc["market"], "holdings": sc["holdings"]}, sc["loss"]))
    return out


def assumptions() -> dict:
    return {"scenarios": [{"name": s["name"], "market": s["market"], "sectors": s["sectors"], "why": s["why"]}
                          for s in SCENARIOS],
            "notes": [
                "Scenario drops are illustrative assumptions by sector, not forecasts.",
                "Holdings without a known sector move by their measured beta × the scenario's market move (beta 1.0 when unmeasured).",
                "Volatility, beta, correlation and drawdown use up to three years of daily closes.",
                "Recovery assumes the stated yearly return and your Roadmap contributions; real recoveries vary widely.",
                "Geography and supply-chain exposure need company country and supplier data the app doesn't have yet.",
            ]}
